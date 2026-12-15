#!/usr/bin/env python3
"""DTGF Social — sandbox RESTORE proof driver (idb edition).

Runs against a FRESH install of the app on a simulator whose server-side
grant has been wiped (premium=0, iap_transactions row removed) while the
sandbox Apple ID already owns the subscription from the purchase proof.

Flow: sign in as the @iaptest member -> Membership -> tap
"Restore purchases" -> complete any sandbox Apple ID prompt -> wait for
the app to reload with "Premium: on" (the plugin reloads the page only
after the server re-validates the restored transaction and re-grants).

Credentials come from the environment. Screenshots/dumps land in
build/proof/ as artifacts.
"""
import json
import os
import re
import subprocess
import sys
import time

UDID = sys.argv[sys.argv.index("--udid") + 1]
OUT = os.path.join("build", "proof")
os.makedirs(OUT, exist_ok=True)
DEMO_EMAIL = os.environ["DEMO_EMAIL"]
DEMO_PASSWORD = os.environ["DEMO_PASSWORD"]
SB_EMAIL = os.environ["SANDBOX_EMAIL"]
SB_PASSWORD = os.environ["SANDBOX_PASSWORD"]
RESTORE_LABEL = "Restore purchases"


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def describe():
    r = run(["idb", "ui", "describe-all", "--udid", UDID, "--json"])
    if r.returncode != 0 or not r.stdout.strip():
        r = run(["idb", "ui", "describe-all", "--udid", UDID])
    try:
        data = json.loads(r.stdout)
        return data if isinstance(data, list) else [data]
    except Exception:
        return []


def texts(elems):
    out = []

    def walk(e):
        if not isinstance(e, dict):
            return
        t = e.get("AXLabel") or e.get("label") or e.get("title") or ""
        if t:
            out.append((str(t), e))
        for c in e.get("children") or []:
            walk(c)

    for e in elems:
        walk(e)
    return out


def find(substr, elems=None):
    elems = elems if elems is not None else describe()
    for t, e in texts(elems):
        if substr.lower() in t.lower():
            return e
    return None


def center(e):
    f = e.get("frame") or e.get("AXFrame") or {}
    if isinstance(f, str):
        nums = [float(x) for x in re.findall(r"[\d.]+", f)]
        if len(nums) >= 4:
            return nums[0] + nums[2] / 2, nums[1] + nums[3] / 2
        return 0, 0
    return (f.get("x", 0) + f.get("width", 0) / 2,
            f.get("y", 0) + f.get("height", 0) / 2)


def tap_elem(e):
    x, y = center(e)
    run(["idb", "ui", "tap", "--udid", UDID, str(int(x)), str(int(y))])
    time.sleep(1)


def tap_text(substr, timeout=30):
    el = wait_for(substr, timeout)
    tap_elem(el)
    return el


def type_text(s):
    run(["idb", "ui", "text", "--udid", UDID, s])
    time.sleep(1)


def wait_for(substr, timeout=60, poll=2):
    end = time.time() + timeout
    while time.time() < end:
        el = find(substr)
        if el:
            return el
        time.sleep(poll)
    raise TimeoutError("not found: " + substr)


def shot(name):
    run(["xcrun", "simctl", "io", UDID, "screenshot",
         os.path.join(OUT, name + ".png")])


def dump(name):
    with open(os.path.join(OUT, name + ".json"), "w") as f:
        json.dump(describe(), f, indent=1)


def scroll_down():
    run(["idb", "ui", "swipe", "--udid", UDID, "--duration", "0.5",
         "200", "600", "200", "300"])
    time.sleep(1)


def main():
    print("restore driver: connecting idb to", UDID)
    print(run(["idb", "connect", UDID]).stdout)
    time.sleep(3)
    shot("r01-launched")

    if find("Welcome back") is None:
        el = find("Log in")
        if el:
            tap_elem(el)
    wait_for("Welcome back", 60)
    tap_text("Email", 30)
    type_text(DEMO_EMAIL)
    tap_text("Password", 30)
    type_text(DEMO_PASSWORD)
    shot("r02-login-filled")
    tap_text("Log in", 30)
    wait_for("Membership", 60)
    shot("r03-signed-in")
    tap_text("Membership", 30)

    # The Restore button sits in the IAP block; scroll until visible.
    el = None
    for _ in range(8):
        el = find(RESTORE_LABEL)
        if el:
            break
        scroll_down()
    if el is None:
        raise TimeoutError("Restore purchases button not found")
    shot("r04-membership-before-restore")
    tap_elem(el)
    time.sleep(3)
    shot("r05-after-restore-tap")

    # Restoring on a fresh device may ask for the sandbox Apple ID first.
    if find("Sign in with Apple ID") is not None or find("Apple ID") is not None:
        el = find("Apple ID")
        if el:
            tap_elem(el)
        type_text(SB_EMAIL)
        el = find("Password")
        if el:
            tap_elem(el)
        type_text(SB_PASSWORD)
        shot("r06-sandbox-signin")
        el = find("Sign In") or find("Sign in") or find("OK")
        if el:
            tap_elem(el)
    time.sleep(3)

    # Or it may ask only for the sandbox password.
    if find("Premium: on") is None and find("Password") is not None:
        el = find("Password")
        if el:
            tap_elem(el)
            type_text(SB_PASSWORD)
            el = (find("Sign In") or find("Sign in") or find("OK")
                  or find("Restore"))
            if el:
                tap_elem(el)

    for label in ("You're subscribed", "Done", "OK"):
        if find("Premium: on") is not None:
            break
        el = find(label)
        if el:
            tap_elem(el)
            break
    shot("r07-after-restore")

    wait_for("Premium: on", 120)
    shot("r08-premium-on")
    print("RESTORE PROOF OK: 'Premium: on' visible after restore")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("RESTORE PROOF FAILED:", e)
        try:
            dump("restore-failure-describe")
            shot("restore-failure")
        except Exception:
            pass
        sys.exit(1)
