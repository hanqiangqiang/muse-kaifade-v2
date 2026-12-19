# Shared code 2026-12-19

huawei/ and xiaomi/ runner.py coord.py watchdog.py device_lock.py are byte-identical shared logic (user 2026-12-19). Per-device differences live only in each config.json: device_id/address, return/join lead (180 vs 120), low_value_gate (xiaomi), four_conditions/display_profile (xiaomi), gap_browse (huawei), prefer_peer (xiaomi), geometry coordinates, task names, followed/focus lists. New phones use the same code with a new config.
Offline verify 2026-12-19: py_compile + test_organize_window + test_join_decision pass on both device dirs (huawei 180/180, xiaomi 120/120 readback). Huawei merged runner deployed 16:34 standby gap; xiaomi files on disk, load readback pending plug-in.
