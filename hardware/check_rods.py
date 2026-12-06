#!/usr/bin/env python3
"""Are the Wi-Fi wave rods (ESP32s) on the network and able to reach the Pi?

Run on the Mac while the Mac, the Pi and the boards share the phone hotspot:

    python3 hardware/check_rods.py              # Pi via the 'elliot-pi' ssh alias, 15 s wait
    python3 hardware/check_rods.py --wait 30    # give slow boards longer to show up

What it does, in order:
  1. Checks the Mac is on the hotspot subnet (172.20.10.x) and pings every address there,
     naming the phone, the Mac and the Pi, so anything else is a board (or a stranger).
  2. Asks the Pi whether something already listens on the rod port (a running demo). If so,
     it shows the "rod connected"/"went away" lines from that demo's log instead of
     interfering with it.
  3. Otherwise it runs a throwaway listener on the Pi for --wait seconds. Each board that
     connects sends "Ready. ..." and then answers "s" (stop, coils off; the rod does not
     move) with "stopped". The report lists each board's address and what it said.

Only the standard library is used; nothing is installed anywhere.
"""

from __future__ import annotations

import argparse
import ipaddress
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

HOTSPOT_NET = ipaddress.ip_network("172.20.10.0/28")  # iPhone hotspots hand out .2 to .14

REMOTE_LISTENER = r'''
import json, select, socket, sys, time
port, wait = int(sys.argv[1]), float(sys.argv[2])
out = {"busy": False, "boards": []}
srv = socket.socket()
srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
try:
    srv.bind(("", port))
except OSError:
    out["busy"] = True
    try:
        out["log"] = open("/tmp/surfcast-listen.log").read().splitlines()[-200:]
    except OSError:
        out["log"] = []
    print(json.dumps(out)); sys.exit(0)
srv.listen(8)
srv.setblocking(False)
boards = {}
deadline = time.monotonic() + wait
while time.monotonic() < deadline:
    rlist = [srv] + [b["sock"] for b in boards.values()]
    ready, _, _ = select.select(rlist, [], [], 0.25)
    for s in ready:
        if s is srv:
            conn, peer = srv.accept()
            conn.setblocking(False)
            boards[peer[0]] = {"sock": conn, "ip": peer[0], "at": round(wait - (deadline - time.monotonic()), 1),
                               "lines": [], "sent_s": False}
            continue
        b = next(b for b in boards.values() if b["sock"] is s)
        try:
            data = s.recv(1024)
        except OSError:
            data = b""
        if not data:
            b["lines"].append("<connection closed>")
            s.close(); b["sock"] = None
            boards = {ip: x for ip, x in boards.items() if x["sock"] is not None}
            continue
        b["lines"] += [l for l in data.decode(errors="replace").replace("\r", "").split("\n") if l]
        if not b["sent_s"]:
            b["sent_s"] = True
            try: s.sendall(b"s\n")
            except OSError: pass
for b in boards.values():
    if b["sock"]:
        b["sock"].close()
    del b["sock"]
out["boards"] = list(boards.values())
print(json.dumps(out))
'''


def run(cmd: list[str], timeout: float = 20) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def mac_address() -> str | None:
    for iface in ("en0", "en1"):
        r = run(["ipconfig", "getifaddr", iface])
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    return None


def pi_address(alias: str) -> str:
    r = run(["ssh", "-G", alias])
    m = re.search(r"^hostname (\S+)$", r.stdout, re.M)
    return m.group(1) if m else alias


def ping(ip: str) -> bool:
    return run(["ping", "-c", "1", "-W", "700", ip], timeout=5).returncode == 0


def sweep(net: ipaddress.IPv4Network) -> list[str]:
    hosts = [str(h) for h in net.hosts()]
    with ThreadPoolExecutor(max_workers=len(hosts)) as pool:
        up = list(pool.map(ping, hosts))
    return [h for h, ok in zip(hosts, up) if ok]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--pi", default="elliot-pi", help="ssh alias or address of the Pi")
    ap.add_argument("--port", type=int, default=5555, help="the --motor tcp: port (default 5555)")
    ap.add_argument("--wait", type=float, default=15, help="seconds to wait for boards (default 15)")
    args = ap.parse_args()

    # 1. network
    mac = mac_address()
    if mac is None:
        print("Mac: no Wi-Fi address at all. Join the hotspot first.")
        return 2
    on_hotspot = ipaddress.ip_address(mac) in HOTSPOT_NET
    print(f"Mac: {mac}" + ("" if on_hotspot else "  <- NOT on the hotspot (expected 172.20.10.x)"))
    pi_ip = pi_address(args.pi)
    print(f"Pi:  {pi_ip} (ssh alias {args.pi})")

    net = HOTSPOT_NET if on_hotspot else ipaddress.ip_network(f"{mac}/24", strict=False)
    print(f"\nPinging {net} ...")
    known = {str(net.network_address + 1): "phone (hotspot gateway)", mac: "this Mac", pi_ip: "the Pi"}
    live = sweep(net)
    strangers = []
    for ip in live:
        label = known.get(ip)
        if label is None:
            label = "unknown -> probably a wave rod"
            strangers.append(ip)
        print(f"  {ip:<15} {label}")
    if pi_ip not in live:
        print(f"\nThe Pi ({pi_ip}) did not answer a ping. Is it on the hotspot? (reboot it after turning the hotspot on)")
        return 2
    if not strangers:
        print("  (no addresses besides phone, Mac and Pi: no board has joined the hotspot yet)")

    # 2 + 3. ask the Pi
    print(f"\nListening on the Pi, port {args.port}, for {args.wait:g} s (boards retry every 3 s) ...")
    try:
        r = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", args.pi,
             "python3", "-", str(args.port), str(args.wait)],
            input=REMOTE_LISTENER, capture_output=True, text=True, timeout=args.wait + 30,
        )
    except subprocess.TimeoutExpired:
        print("ssh to the Pi hung; check the connection by hand (ssh elliot-pi).")
        return 2
    if r.returncode != 0 or not r.stdout.strip():
        print(f"ssh to the Pi failed:\n{r.stderr.strip()}")
        return 2
    import json

    report = json.loads(r.stdout.strip().splitlines()[-1])

    if report["busy"]:
        print(f"Port {args.port} is already taken on the Pi: a surfcast listener/demo is running.")
        rod_lines = [l for l in report["log"] if "rod connected" in l or "went away" in l or "no rod" in l]
        if rod_lines:
            print("Its log says (latest last):")
            for l in rod_lines[-8:]:
                print("  " + l)
        else:
            print("Its log (/tmp/surfcast-listen.log) has no rod lines yet.")
        print("Stop the demo (ssh elliot-pi 'pkill -f \"[s]urfcast listen\"') to run the standalone test.")
        return 0

    boards = report["boards"]
    print()
    if not boards:
        print(f"RESULT: no board connected to the Pi within {args.wait:g} s.")
        if strangers:
            print("  Devices are on the hotspot but did not connect; check they run the Wi-Fi sketch,")
            print(f"  that PI_IP in the sketch is {pi_ip}, and give them ~25 s after a reset.")
        else:
            print("  Nothing joined the hotspot: check the boards have USB power, the hotspot has")
            print("  'Maximize Compatibility' on (2.4 GHz), and the sketch's WIFI_SSID/WIFI_PASS.")
        return 1

    ok = 0
    for b in boards:
        said = " | ".join(b["lines"]) or "(silent)"
        good = any("stopped" in l for l in b["lines"])
        ok += good
        print(f"  {b['ip']:<15} connected after {b['at']:>4} s   {'OK ' if good else 'odd'}  said: {said}")
    print(f"\nRESULT: {len(boards)} board(s) connected, {ok} answered commands.")
    return 0 if ok == len(boards) else 1


if __name__ == "__main__":
    sys.exit(main())
