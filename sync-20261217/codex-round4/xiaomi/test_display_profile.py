# -*- coding: utf-8 -*-
"""Offline tests for display_profile with a fake adb phone."""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import display_profile as dp


class FakePhone:
    def __init__(self, profile="draw", reachable=True, wifi="Younger的wifi_5G",
                 charging=True, foreground="com.ss.android.ugc.aweme"):
        self.reachable = reachable
        self.wifi = wifi
        self.charging = charging
        self.foreground = foreground
        if profile == "draw":
            self.size_override = "720x1600"; self.density_override = 293
            self.peak = "60"; self.anim = "0"
        else:
            self.size_override = None; self.density_override = None
            self.peak = "120.0"; self.anim = "1.0"
        self.commands = []

    def run(self, args, timeout=15):
        self.commands.append(args)
        if args[-1] == "get-state":
            return (0, "device\n", "") if self.reachable else (1, "", "offline")
        if not self.reachable:
            return (1, "", "device offline")
        cmd = args[-1]
        if cmd == "wm size; wm density":
            out = "Physical size: 1080x2400\n"
            if self.size_override:
                out += "Override size: %s\n" % self.size_override
            out += "Physical density: 440\n"
            if self.density_override:
                out += "Override density: %d\n" % self.density_override
            return 0, out, ""
        if cmd.startswith("settings get system peak_refresh_rate"):
            return 0, "\n".join([self.peak, self.anim, self.anim, self.anim]) + "\n", ""
        if "dumpsys wifi" in cmd:
            return 0, "mWifiInfo SSID: %s\n" % self.wifi, ""
        if "dumpsys battery" in cmd:
            return 0, "AC powered: %s\nUSB powered: false\nstatus: 2\n" % (
                "true" if self.charging else "false"), ""
        if "dumpsys window" in cmd:
            return 0, "mCurrentFocus=Window{abc u0 %s/.Main}\n" % self.foreground, ""
        # apply commands, possibly several joined with '; '
        for part in cmd.split("; "):
            part = part.strip()
            if part == "wm size reset":
                self.size_override = None
            elif part.startswith("wm size "):
                self.size_override = part.split()[-1]
            elif part == "wm density reset":
                self.density_override = None
            elif part.startswith("wm density "):
                self.density_override = int(part.split()[-1])
            elif part.startswith("settings put system peak_refresh_rate "):
                self.peak = part.split()[-1]
            elif part.startswith("settings put global "):
                self.anim = part.split()[-1]
            else:
                return 1, "", "unknown command %s" % part
        return 0, "", ""


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        raise SystemExit(1)


with tempfile.TemporaryDirectory() as td:
    # draw -> original on unplug/return, verified readback, state persisted
    phone = FakePhone("draw", charging=False)
    ok, reason, adb_ok = dp.gate_check("dev", run=phone.run)
    check("gate fails when unplugged", not ok and adb_ok and "未充电" in reason)
    ok, data = dp.apply_display_profile("dev", "original", "gate fail unplug", td,
                                        run=phone.run, sleep=lambda s: None)
    check("restore original ok", ok and not data["pending"] and data["profile"] == "original")
    check("readback original values", data["readback"]["size"] == "1080x2400"
          and data["readback"]["density"] == 440
          and data["readback"]["peak_refresh_rate"] == 120.0
          and all(v == 1.0 for v in data["readback"]["animation_scales"].values()))
    saved = json.load(open(os.path.join(td, "display_profile.json"), encoding="utf-8"))
    check("state file verified original", saved["profile"] == "original" and not saved["pending"])

    # original -> draw before next start
    phone.charging = True
    ok, reason, adb_ok = dp.gate_check("dev", run=phone.run)
    check("gate passes when home+charging+idle", ok and adb_ok)
    ok, data = dp.apply_display_profile("dev", "draw", "gate pass start", td,
                                        run=phone.run, sleep=lambda s: None)
    check("apply draw ok", ok and data["readback"]["size"] == "720x1600"
          and data["readback"]["density"] == 293
          and data["readback"]["peak_refresh_rate"] == 60.0
          and all(v == 0.0 for v in data["readback"]["animation_scales"].values()))

    # idempotent: already in profile, no apply command sent
    n = len(phone.commands)
    ok, data = dp.apply_display_profile("dev", "draw", "again", td,
                                        run=phone.run, sleep=lambda s: None)
    sent = [c[-1] for c in phone.commands[n:]]
    check("idempotent no re-apply", ok and data["already_in_profile"]
          and not any("wm size 720" in s for s in sent))

    # unreachable phone: restore stays pending, never claimed verified
    phone.reachable = False
    ok, reason, adb_ok = dp.gate_check("dev", run=phone.run)
    check("gate adb unreachable", not ok and not adb_ok)
    ok, data = dp.apply_display_profile("dev", "original", "unreachable", td,
                                        run=phone.run, sleep=lambda s: None)
    check("unreachable restore pending", not ok and data["pending"]
          and data["desired_profile"] == "original" and data["error"])
    # phone comes back (still unplugged): pending restore completes
    phone.reachable = True; phone.charging = False
    ok, data = dp.apply_display_profile("dev", "original", "watchdog retry", td,
                                        run=phone.run, sleep=lambda s: None)
    check("pending restore completes on return", ok and not data["pending"])

    # someone using another app / off home wifi: gate fails, adb still ok
    phone.charging = True; phone.foreground = "com.tencent.mm"
    ok, reason, adb_ok = dp.gate_check("dev", run=phone.run)
    check("gate fails when in use", not ok and adb_ok and "有人在用" in reason)
    phone.foreground = "com.miui.home"; phone.wifi = "CoffeeShop"
    ok, reason, adb_ok = dp.gate_check("dev", run=phone.run)
    check("gate fails off home wifi", not ok and adb_ok and "不在家里WiFi" in reason)

    # parse: override wins, physical fallback
    st = dp.parse_display_state(
        "Physical size: 1080x2400\nOverride size: 720x1600\nPhysical density: 440\nOverride density: 293\n",
        "60\n0\n0\n0\n")
    check("parse draw", dp.state_matches(st, "draw") and not dp.state_matches(st, "original"))
    st = dp.parse_display_state("Physical size: 1080x2400\nPhysical density: 440\n",
                                "120.0\n1.0\n1.0\n1.0\n")
    check("parse original", dp.state_matches(st, "original"))

print("ALL PASS")
