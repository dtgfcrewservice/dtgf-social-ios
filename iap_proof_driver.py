#!/usr/bin/env python3
"""DTGF Social — sandbox purchase proof driver (idb edition).

The app under test is launched by simctl BEFORE this script runs (a
normal launch, like a real phone). This driver then uses idb to:
sign in as the @iaptest member -> Membership -> tap Buy on Premium
Monthly -> complete the purchase with the sandbox tester Apple ID ->
wait for the app to reload with "Premium: on" (the plugin reloads the
page only after the server confirms the grant).

Credentials come from the environment (Codemagic's iap_proof group).
Screenshots and describe dumps land in build/proof/ as artifacts.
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
BUY_LABEL = "Buy in the iPhone app \u2014 $3/month (Apple)"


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


def main():
    print("driver: connecting idb to", UDID)
    print(run(["idb", "connect", UDID]).stdout)
    time.sleep(3)
    raw = run(["idb", "ui", "describe-all", "--udid", UDID])
    print("driver: describe-all sample:", raw.stdout[:400])
    shot("01-launched")

    if find("Welcome back") is None:
        el = find("Log in")
        if el:
            tap_elem(el)
    wait_for("Welcome back", 60)
    tap_text("Email", 30)
    type_text(DEMO_EMAIL)
    tap_text("Password", 30)
    type_text(DEMO_PASSWORD)
    shot("02-login-filled")
    tap_text("Log in", 30)
    wait_for("Membership", 60)
    shot("03-signed-in")
    tap_text("Membership", 30)
    wait_for("Buy in the iPhone app", 60)
    for _ in range(6):
        if find(BUY_LABEL):
            break
        run(["idb", "ui", "swipe", "--udid", UDID, "--duration", "0.5",
             "200", "600", "200", "300"])
        time.sleep(1)
    shot("04-membership")
    tap_text(BUY_LABEL, 30)
    time.sleep(3)
    shot("05-after-buy")

    # First sandbox purchase asks for the sandbox Apple ID.
    if find("Sign in with Apple ID") is not None or find("Apple ID") is not None:
        el = find("Apple ID")
        if el:
            tap_elem(el)
        type_text(SB_EMAIL)
        el = find("Password")
        if el:
            tap_elem(el)
        type_text(SB_PASSWORD)
        shot("06-sandbox-signin")
        el = find("Sign In") or find("Sign in")
        if el:
            tap_elem(el)

    wait_for("Subscribe", 90)
    shot("07-confirm-sheet")
    tap_text("Subscribe", 30)
    time.sleep(3)

    # Sandbox sometimes asks for the password once more after Subscribe.
    if find("Password") is not None and (find("Subscribe") is not None
                                         or find("Confirm") is not None):
        el = find("Password")
        if el:
            tap_elem(el)
        type_text(SB_PASSWORD)
        el = find("Subscribe") or find("Confirm")
        if el:
            tap_elem(el)

    for label in ("You're subscribed", "Done", "OK"):
        el = find(label)
        if el:
            tap_elem(el)
            break
    shot("08-after-purchase")

    wait_for("Premium: on", 120)
    shot("09-premium-on")
    print("PROOF OK: 'Premium: on' visible after sandbox purchase")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("PROOF FAILED:", e)
        try:
            dump("failure-describe")
            shot("failure")
        except Exception:
            pass
        sys.exit(1)
