# LifecycleTUI

Терминальный интерфейс для ROS2 lifecycle-нод. Отображает и позволяет переключать состояния нод.

![LifecycleTUI](assets/lifecycle_tui_interface.png)

Для запуска требуются: `rclpy`, `lifecycle_msgs`, `textual` и `rich`.

```bash
pip install textual==6.8.0 # установка textual
python3 lifecycle_tui.py
```

Список нод обновляется, раз в пару секунд. Горячие клавиши:`r` — обновить список нод принудительно, `q` — выход.
