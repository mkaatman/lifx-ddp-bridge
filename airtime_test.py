#!/usr/bin/env python3
"""Airtime stress test: ramp LIFX Set64 traffic and watch for a 2.4 GHz radio lockup.

Round-robins Set64 (715, ~558-byte UDP datagrams) across the chandelier candles at a fixed
total rate per step, painting random dim/bright zone patterns, while a probe loop pings
2.4 GHz clients every 2 s. If most probes fail for --trip seconds the load stops at once,
then probing continues for --watch seconds to see whether the radio recovers on its own.

Release the bulbs from the bridge first (WLED preset 15 "Chandelier release").
Run from the wired Node-RED host:

  python3 airtime_test.py --steps 200,300,400,500 --step-secs 180 --log airtime.log
"""
import argparse, json, os, random, socket, struct, subprocess, threading, time

ap = argparse.ArgumentParser()
ap.add_argument("--steps", default="200,300,400,500", help="total Set64 msgs/s per step")
ap.add_argument("--step-secs", type=float, default=180)
ap.add_argument("--baseline", type=float, default=120)
ap.add_argument("--watch", type=float, default=600, help="seconds to keep probing after load stops")
ap.add_argument("--trip", type=float, default=20, help="seconds of mostly-failed probes before aborting")
ap.add_argument("--probes", default="192.168.20.10,192.168.20.19,192.168.20.30,192.168.20.31,192.168.20.40,192.168.2.55")
ap.add_argument("--log", default="airtime.log")
a = ap.parse_args()

HERE = os.path.dirname(os.path.abspath(__file__))
bulbs = [b for b in json.load(open(os.path.join(HERE, "chandelier_bulbs.json")))["bulbs"]]
sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
logf = open(a.log, "a", buffering=1)
phase, stop_load, sent = "baseline", threading.Event(), [0]


def log(msg):
    line = f"{time.strftime('%H:%M:%S')} [{phase}] {msg}"
    print(line, flush=True)
    logf.write(line + "\n")


def set64(b):
    w = b["matrix"][0]
    n = w * b["matrix"][1]
    zs = b"".join(struct.pack("<HHHH", 43690, 65535 if random.random() < 0.8 else 0,
                              int(65535 * (0.08 if random.random() < 0.85 else 1.0)), 3500) for _ in range(n))
    payload = bytes([0, 1, 0, 0, 0, w]) + struct.pack("<I", 0) + zs + b"\0" * 8 * (64 - n)
    tgt = bytes.fromhex(b["target"].replace(":", "")) + b"\0\0"
    p = (struct.pack("<HHI", 36 + len(payload), 1024 | 0x1000, 0x41495254) + tgt + b"\0" * 6 +
         bytes([0, 0]) + struct.pack("<QHH", 0, 715, 0) + payload)
    sock.sendto(p, (b["ip"], 56700))


def load(rate, secs):
    interval, nxt, end, i = 1.0 / rate, time.time(), time.time() + secs, 0
    while time.time() < end and not stop_load.is_set():
        set64(bulbs[i % len(bulbs)]); i += 1; sent[0] += 1
        nxt += interval
        d = nxt - time.time()
        if d > 0:
            time.sleep(d)


def ping(ip):
    iface = ["-I", "eth1"] if ip.startswith("192.168.20.") else []
    r = subprocess.run(["ping", "-c1", "-W1", *iface, ip], capture_output=True, text=True)
    if r.returncode:
        return None
    m = [x for x in r.stdout.split() if x.startswith("time=")]
    return float(m[0][5:]) if m else 0.0


def probe_loop(done):
    bad_since = None
    probes = a.probes.split(",")
    last_sent, last_t = 0, time.time()
    while not done.is_set():
        res = {}
        ths = [threading.Thread(target=lambda ip=ip: res.__setitem__(ip, ping(ip))) for ip in probes]
        [t.start() for t in ths]; [t.join() for t in ths]
        ok = sum(v is not None for v in res.values())
        now = time.time()
        rate = (sent[0] - last_sent) / (now - last_t); last_sent, last_t = sent[0], now
        log(f"tx {rate:4.0f}/s  probes {ok}/{len(probes)}  " +
            "  ".join(f"{ip.split('.', 2)[2]}:{'--' if v is None else f'{v:.0f}ms'}" for ip, v in res.items()))
        if ok <= len(probes) // 3:
            bad_since = bad_since or now
            if now - bad_since >= a.trip and not stop_load.is_set():
                log(f"TRIP: probes mostly failing for {a.trip:.0f}s — stopping load")
                stop_load.set()
        else:
            bad_since = None
        time.sleep(max(0, 2 - (time.time() - now)))


done = threading.Event()
pt = threading.Thread(target=probe_loop, args=(done,), daemon=True); pt.start()
log(f"start: steps {a.steps} x {a.step_secs:.0f}s, {len(bulbs)} candles")
time.sleep(a.baseline)
for r in [int(x) for x in a.steps.split(",")]:
    if stop_load.is_set():
        break
    phase = f"load {r}/s"
    log(f"=== step {r} msgs/s")
    load(r, a.step_secs)
stopped = time.time()
phase = "after (tripped)" if stop_load.is_set() else "after"
log(f"=== load stopped; {sent[0]} Set64 sent; watching {a.watch:.0f}s")
time.sleep(a.watch)
done.set(); pt.join()
log("=== end")
