#!/usr/bin/env python3
"""CUBIC vs BBR over tc netem, run inside a BBR-capable Linux VM.

The Docker Desktop LinuxKit kernel used for the kind testbed does not include
tcp_bbr, so the congestion-control comparison is run here in a Lima Ubuntu VM
whose kernel has BBR. A veth pair across two network namespaces emulates a
pod-to-pod link; netem is applied to the client side and iperf3 measures
throughput + retransmits under CUBIC and BBR for each impairment.

Must run as root (network namespaces). Writes JSONL to --out.
"""
import json, subprocess, sys, time, argparse

CONDITIONS = {
    "baseline": "",
    "loss-1pct": "loss 1%",
    "loss-5pct": "loss 5%",
    "delay-50ms": "delay 50ms",
    "delay-100ms": "delay 100ms",
    "rate-1gbit": "rate 1gbit",
    "rate-100mbit": "rate 100mbit",
}


def run(cmd, **kw):
    return subprocess.run(cmd, shell=True, text=True, capture_output=True, **kw)


def setup():
    run("ip netns del ns1 2>/dev/null; ip netns del ns2 2>/dev/null")
    run("ip netns add ns1"); run("ip netns add ns2")
    run("ip link add veth-a netns ns1 type veth peer name veth-b netns ns2")
    run("ip -n ns1 addr add 10.0.0.1/24 dev veth-a")
    run("ip -n ns2 addr add 10.0.0.2/24 dev veth-b")
    for ns, dev in (("ns1", "veth-a"), ("ns2", "veth-b"), ("ns1", "lo"), ("ns2", "lo")):
        run(f"ip -n {ns} link set {dev} up")


def set_netem(spec):
    run("ip netns exec ns1 tc qdisc del dev veth-a root 2>/dev/null")
    if spec:
        r = run(f"ip netns exec ns1 tc qdisc add dev veth-a root netem {spec}")
        if r.returncode:
            raise RuntimeError(r.stderr)


def iperf(cc, dur, retries=4):
    for attempt in range(retries):
        r = run(f"ip netns exec ns1 iperf3 -c 10.0.0.2 -C {cc} -t {dur} -J",
                timeout=dur + 30)
        if r.returncode == 0:
            e = json.loads(r.stdout)["end"]
            return (e["sum_received"]["bits_per_second"] / 1e6,
                    e["sum_sent"].get("retransmits", 0))
        time.sleep(3)
    raise RuntimeError("iperf failed: " + r.stderr)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--trials", type=int, default=5)
    ap.add_argument("--duration", type=int, default=8)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()

    run("modprobe tcp_bbr 2>/dev/null")
    avail = open("/proc/sys/net/ipv4/tcp_available_congestion_control").read().split()
    print("available congestion control:", avail, file=sys.stderr)
    ccs = [c for c in ("cubic", "bbr") if c in avail]
    if "bbr" not in ccs:
        print("ERROR: bbr not available in this kernel", file=sys.stderr)
        sys.exit(1)

    run("pkill -f 'iperf3 -s' 2>/dev/null"); time.sleep(1)
    setup()
    srv = subprocess.Popen("ip netns exec ns2 iperf3 -s", shell=True)
    time.sleep(2)

    with open(a.out, "w") as fh:
        for cond, spec in CONDITIONS.items():
            set_netem(spec)
            for cc in ccs:
                for t in range(a.trials):
                    mbps, retr = iperf(cc, a.duration)
                    for metric, val, unit in (("throughput", mbps, "Mbit/s"),
                                              ("retransmits", retr, "count")):
                        fh.write(json.dumps({
                            "experiment": "bbr", "condition": cond, "cc": cc,
                            "trial": t, "metric": metric, "value": val,
                            "unit": unit}) + "\n")
                    fh.flush()
            print(f"{cond}: done", file=sys.stderr)

    srv.terminate()
    run("ip netns del ns1; ip netns del ns2")
    print("wrote", a.out)


if __name__ == "__main__":
    main()
