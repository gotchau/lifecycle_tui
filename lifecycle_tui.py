from __future__ import annotations

import threading
from typing import Literal

import rclpy
from rclpy.node import Node
from lifecycle_msgs.srv import GetState, ChangeState, GetAvailableTransitions
from lifecycle_msgs.msg import Transition
from rich.cells import cell_len
from textual.app import App, ComposeResult
from textual.containers import Horizontal, HorizontalGroup, VerticalGroup, VerticalScroll
from textual.content import Content
from textual.css.query import NoMatches
from textual.events import Resize
from textual.geometry import Size
from textual.widget import Widget
from textual.widgets import Header, Footer, Button, Static, Log, Label

LayoutMode = Literal["stack", "semi", "short", "wide"]
STATES = ("unconfigured", "inactive", "active", "finalized")
SHORT = dict(zip(STATES, ("unconf", "inact", "act", "fin")))
ACTIVE = tuple(f"active-{name}" for name in STATES)
TRANSITIONS = {
    "cfg": ("Configure", "Conf", {Transition.TRANSITION_CONFIGURE}),
    "act": ("Activate", "Act", {Transition.TRANSITION_ACTIVATE}),
    "deact": ("Deactivate", "Deact", {Transition.TRANSITION_DEACTIVATE}),
    "clean": ("Cleanup", "Clean", {Transition.TRANSITION_CLEANUP}),
    "shut": ("Shutdown", "Shut", {
        Transition.TRANSITION_UNCONFIGURED_SHUTDOWN,
        Transition.TRANSITION_INACTIVE_SHUTDOWN,
        Transition.TRANSITION_ACTIVE_SHUTDOWN,
    }),
}
STATE_CH = dict(zip("UIAF", STATES))  # UIAF — states, cvdes — buttons TRANSITIONS
BTN_CH = dict(zip("cvdes", TRANSITIONS))
INLINE = {"wide": "U>c>I>v>A|de|Fs", "short": "UcIvA|de|Fs"}
STACK = (("U", "c"), ("I", "v"), ("A", "d"), (None, "e"), ("F", "s"))


def layout_mode_for_width(width: int) -> LayoutMode:
    if width >= 127:
        return "wide"
    if width >= 76:
        return "short"
    if width >= 72:
        return "semi"
    return "stack"


class RosLifecycleClient(Node):
    def __init__(self) -> None:
        super().__init__("lm_tui")
        self._client_cache: dict = {}
        self._lock = threading.Lock()

    def _client(self, srv_type, name):
        with self._lock:
            if name not in self._client_cache:
                self._client_cache[name] = self.create_client(srv_type, name)
            return self._client_cache[name]

    def find_lifecycle_nodes(self) -> list[str]:
        suffix = "/get_state"
        return sorted(
            name.removesuffix(suffix)
            for name, types in self.get_service_names_and_types()
            if name.endswith(suffix) and "lifecycle_msgs/srv/GetState" in types
        )

    def get_node_info(self, node: str) -> tuple[str, set[int]]:
        state_c = self._client(GetState, f"{node}/get_state")
        trans_c = self._client(GetAvailableTransitions, f"{node}/get_available_transitions")
        if not state_c.wait_for_service(timeout_sec=0.3):
            return "offline", set()
        state_fut = state_c.call_async(GetState.Request())
        trans_fut = trans_c.call_async(GetAvailableTransitions.Request())
        for fut in (state_fut, trans_fut):
            rclpy.spin_until_future_complete(self, fut, timeout_sec=0.5)
        state, trans = state_fut.result(), trans_fut.result()
        label = state.current_state.label if state else "unknown"
        ids = {t.transition.id for t in trans.available_transitions} if trans else set()
        return label, ids

    def trigger_transition(self, node: str, transition_id: int) -> bool:
        client = self._client(ChangeState, f"{node}/change_state")
        if not client.wait_for_service(timeout_sec=0.5):
            return False
        req = ChangeState.Request()
        req.transition.id = transition_id
        fut = client.call_async(req)
        rclpy.spin_until_future_complete(self, fut, timeout_sec=2.0)
        res = fut.result()
        return bool(res and res.success)


class TransitionButton(Button):
    DEFAULT_CSS = "TransitionButton { line-pad: initial; }"

    def get_content_width(self, container: Size, viewport: Size) -> int:
        label = self.label
        text = label.plain if isinstance(label, Content) else str(label)
        return max(cell_len(line) for line in (text.splitlines() or [""]))


class NodePipelineRow(Horizontal):
    def __init__(self, node_name: str, mode: LayoutMode = "wide") -> None:
        super().__init__(classes=f"node-row mode-{mode}")
        self.node_name = node_name
        self.mode = mode
        self._built = mode
        self.transitions: dict[str, int] = {}
        self._state = ""
        self._available: set[int] = set()

    def compose(self) -> ComposeResult:
        self._built = self.mode
        yield Label(self.node_name, classes="node-name", markup=False)
        yield from self._body()

    def _piece(self, token: str) -> Widget:
        if token == ">":
            return Static("→", classes="arrow", markup=False)
        if token == "|":
            return Static("│", classes="sep", markup=False)
        if token in STATE_CH:
            key = STATE_CH[token]
            text = SHORT[key] if self.mode == "short" else key
            return Static(text, id=f"st_{key}", classes="state-badge", markup=False)
        key = BTN_CH[token]
        full, short, _ids = TRANSITIONS[key]
        return TransitionButton(
            short if self.mode == "short" else full,
            variant="error" if key == "shut" else "default",
            id=f"btn_{key}",
            classes="trans-btn",
            disabled=True,
            compact=True,
        )

    def _group(self, spec: str, classes: str) -> HorizontalGroup:
        return HorizontalGroup(*(self._piece(ch) for ch in spec), classes=classes)

    def _body(self) -> list[Widget]:
        if self.mode == "stack":
            lines = []
            for state, key in STACK:
                slot = self._piece(state) if state else Static("", classes="state-slot", markup=False)
                lines.append(HorizontalGroup(slot, self._piece(key), classes="stack-line"))
            return [VerticalGroup(*lines, classes="pipeline")]
        if self.mode == "semi":
            return [VerticalGroup(
                self._group("U>I>A|F", "state-line"),
                self._group("cvdes", "button-line"),
                classes="pipeline",
            )]
        return [self._piece(ch) for ch in INLINE[self.mode]]

    async def set_layout(self, mode: LayoutMode) -> None:
        if mode == self.mode:
            return
        self.remove_class(f"mode-{self.mode}")
        self.mode = mode
        self.add_class(f"mode-{mode}")
        if self.is_attached and self.is_mounted:
            await self.recompose()
            self._paint()

    def on_mount(self) -> None:
        if self._built == self.mode:
            self._paint()
        else:
            self.call_later(self._sync_layout)

    async def _sync_layout(self) -> None:
        if self.is_attached and self._built != self.mode:
            await self.recompose()
            self._paint()

    def update_pipeline(self, state: str, available: set[int]) -> None:
        self._state = state
        self._available = set(available)
        self._paint()

    def _paint(self) -> None:
        try:
            badges = [self.query_one(f"#st_{name}", Static) for name in STATES]
        except NoMatches:
            return
        for badge, name in zip(badges, STATES):
            badge.remove_class(*ACTIVE)
            badge.set_class(self._state == name, f"active-{name}")
        self.transitions.clear()
        for key, (_full, _short, ids) in TRANSITIONS.items():
            button = self.query_one(f"#btn_{key}", Button)
            hit = ids & self._available
            button.disabled = not hit
            if hit:
                self.transitions[key] = next(iter(hit))


class LifecycleTUI(App):
    CSS = """
    Screen { layout: vertical; }
    #nodes_container { height: 1fr; padding: 0 1; }
    .node-row { height: auto; width: 1fr; align: left top; padding: 0; border-bottom: solid $surface-lighten-1; }
    .node-row:hover { background: $surface-lighten-1; }
    .node-name { width: 24; height: 1; text-style: bold; color: $text; text-wrap: nowrap; text-overflow: ellipsis; }
    .node-row.mode-stack .node-name { width: 20; margin-right: 1; }
    .pipeline { width: 1fr; height: auto; }
    .stack-line, .state-line, .button-line { height: 1; width: 1fr; }
    .state-badge { width: auto; height: 1; padding: 0; margin-right: 1; color: $text-disabled; background: $surface; content-align: left middle; }
    .node-row.mode-stack .state-badge, .state-slot { width: 12; height: 1; margin-right: 1; }
    .active-unconfigured { color: black; background: #eab308; text-style: bold; }
    .active-inactive { color: white; background: #2563eb; text-style: bold; }
    .active-active { color: black; background: #22c55e; text-style: bold; }
    .active-finalized { color: white; background: #dc2626; text-style: bold; }
    .arrow, .sep { width: 1; height: 1; margin-right: 1; }
    .arrow { color: $text-disabled; }
    .sep { color: $surface-lighten-2; }
    Button.trans-btn { height: 1; min-height: 1; min-width: 0; width: auto; margin: 0 1 0 0; padding: 0; border: none; }
    Button.trans-btn:disabled { opacity: 0.25; }
    Log { height: 6; border-top: solid $primary; }
    """
    BINDINGS = [("r", "refresh", "Refresh"), ("q", "quit", "Quit")]

    def __init__(self, ros_node: RosLifecycleClient) -> None:
        super().__init__()
        self.ros = ros_node
        self.node_rows: dict[str, NodePipelineRow] = {}
        self._layout_mode: LayoutMode = "wide"

    def compose(self) -> ComposeResult:
        yield Header()
        yield VerticalScroll(id="nodes_container")
        yield Log(id="log_view")
        yield Footer()

    def on_mount(self) -> None:
        self._layout_mode = layout_mode_for_width(self.size.width)
        self.action_refresh()
        self.set_interval(2.0, self.action_refresh)

    async def on_resize(self, event: Resize) -> None:
        mode = layout_mode_for_width(event.size.width)
        if mode == self._layout_mode:
            return
        self._layout_mode = mode
        for row in list(self.node_rows.values()):
            await row.set_layout(mode)

    def action_refresh(self) -> None:
        def worker() -> None:
            nodes = self.ros.find_lifecycle_nodes()
            info = {node: self.ros.get_node_info(node) for node in nodes}
            self.call_from_thread(self._apply_updates, nodes, info)

        threading.Thread(target=worker, daemon=True).start()

    def _apply_updates(self, nodes: list[str], info: dict) -> None:
        container = self.query_one("#nodes_container", VerticalScroll)
        for name in [name for name in self.node_rows if name not in nodes]:
            self.node_rows.pop(name).remove()
        for name in nodes:
            row = self.node_rows.get(name)
            if row is None:
                row = self.node_rows[name] = NodePipelineRow(name, self._layout_mode)
                container.mount(row)
            row.update_pipeline(*info[name])

    def on_button_pressed(self, event: Button.Pressed) -> None:
        try:
            row = event.button.query_ancestor(NodePipelineRow)
        except NoMatches:
            return
        button_id = event.button.id or ""
        transition_id = row.transitions.get(button_id.removeprefix("btn_"))
        if not button_id.startswith("btn_") or transition_id is None:
            return

        node_name, label = row.node_name, str(event.button.label)
        log = self.query_one(Log)
        log.write_line(f"[{node_name}] ➔ {label}...")
        event.button.disabled = True

        def worker() -> None:
            ok = self.ros.trigger_transition(node_name, transition_id)
            status = "OK" if ok else "FAIL"
            self.call_from_thread(log.write_line, f"[{node_name}] {label}: {status}")
            self.call_from_thread(self.action_refresh)

        threading.Thread(target=worker, daemon=True).start()


def main() -> None:
    rclpy.init()
    ros_node = RosLifecycleClient()
    try:
        LifecycleTUI(ros_node).run()
    finally:
        ros_node.destroy_node()
        rclpy.shutdown()


if __name__ == "__main__":
    main()