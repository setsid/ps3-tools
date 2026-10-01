import concurrent.futures
import ipaddress
import socket
import subprocess
import sys

from .parsers import looks_like_webman, parse_ip_addr_devices, \
    parse_ip_route_default, parse_ipconfig_adapters, webman_score
from .transport import tcp_open

DEFAULT_WORKERS = 64
DEFAULT_CONNECT_TIMEOUT = 0.4

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class Interface:
    def __init__(self, address, device="", gateway="", default_route=False):
        self.address = address
        self.device = device
        self.gateway = gateway
        self.default_route = default_route

    @property
    def leads_out(self):
        return bool(self.default_route
                    or (self.gateway and self.gateway != "0.0.0.0"))

    def __repr__(self):
        return (f"<Interface {self.address} on {self.device!r} "
                f"gateway={self.gateway!r}>")


def local_interfaces(runner=None):
    runner = runner or _run
    if sys.platform == "win32":
        return _windows_interfaces(runner)
    found = _posix_interfaces(runner)
    if found:
        return found
    return _windows_interfaces(runner)


def _windows_interfaces(runner):
    interfaces = []
    for adapter in parse_ipconfig_adapters(runner(["ipconfig"])):
        for address in adapter["addresses"]:
            interfaces.append(Interface(address, adapter["name"],
                                        adapter["gateway"]))
    return interfaces


def _posix_interfaces(runner):
    devices = parse_ip_addr_devices(runner(["ip", "-4", "addr", "show"]))
    if not devices:
        return []
    routes = {}
    for route in parse_ip_route_default(
            runner(["ip", "route", "show", "default"])):
        routes.setdefault(route["device"], route["gateway"])
    interfaces = []
    for device in devices:
        for address in device["addresses"]:
            name = device["name"]
            interfaces.append(Interface(address, name, routes.get(name, ""),
                                        name in routes))
    return interfaces


def local_addresses(runner=None):
    found = [interface.address for interface in local_interfaces(runner)]
    if found:
        return found
    return _fallback_address()


def _run(command):
    try:
        proc = subprocess.run(command, capture_output=True, text=True,
                              errors="replace", timeout=15,
                              creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return ""
    return f"{proc.stdout}\n{proc.stderr}"


def _fallback_address():
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("10.255.255.255", 9))
        return [probe.getsockname()[0]]
    except OSError:
        return []
    finally:
        probe.close()


def subnet_hosts(address, skip_self=True):
    try:
        network = ipaddress.ip_network(f"{address}/24", strict=False)
    except ValueError:
        return []
    return [str(host) for host in network.hosts()
            if not (skip_self and str(host) == address)]


VIRTUAL_SUBNETS = ("192.168.56.", "192.168.99.", "192.168.137.",
                   "192.168.140.", "192.168.174.", "192.168.186.",
                   "192.168.229.", "192.168.248.")

HYPERV_RANGE = ipaddress.ip_network("172.16.0.0/12")

MAX_SUBNETS = 4


def _as_interface(item):
    if isinstance(item, Interface):
        return item
    return Interface(str(item))


def address_rank(address, leads_out=False):
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return None
    if (parsed.version != 4 or not parsed.is_private or parsed.is_loopback
            or parsed.is_link_local):
        return None
    if leads_out:
        return 0
    score = 1
    if address.endswith(".1"):
        score += 2
    if address.startswith(VIRTUAL_SUBNETS):
        score += 2
    if not address.startswith("192.168."):
        score += 1
    if parsed in HYPERV_RANGE:
        score += 1
    return score


def choose_subnets(interfaces, limit=MAX_SUBNETS):
    ranked = []
    for order, item in enumerate(interfaces or []):
        interface = _as_interface(item)
        rank = address_rank(interface.address, interface.leads_out)
        if rank is None:
            continue
        ranked.append((rank, order, interface.address))
    ranked.sort()
    if ranked and ranked[0][0] == 0:
        ranked = [entry for entry in ranked if entry[0] == 0]
    chosen = []
    seen = set()
    for _rank, _order, address in ranked:
        network = subnet_label(address)
        if network in seen:
            continue
        seen.add(network)
        chosen.append(address)
        if len(chosen) >= max(1, limit):
            break
    return chosen


def preferred_address(interfaces):
    chosen = choose_subnets(interfaces, limit=1)
    return chosen[0] if chosen else ""


def subnet_label(address):
    try:
        return str(ipaddress.ip_network(f"{address}/24", strict=False))
    except ValueError:
        return ""


def scan_hosts(addresses, exclude=()):
    skip = set(exclude) | set(addresses)
    hosts = []
    seen = set()
    for address in addresses:
        for host in subnet_hosts(address, skip_self=False):
            if host in skip or host in seen:
                continue
            seen.add(host)
            hosts.append(host)
    return hosts


class Candidate:
    def __init__(self, address, score, markers, title=""):
        self.address = address
        self.score = score
        self.markers = markers
        self.title = title

    def __repr__(self):
        return f"<Candidate {self.address} score={self.score} {self.title!r}>"


def _title_of(body):
    import re
    match = re.search(r"(?is)<title[^>]*>(.*?)</title>", body or "")
    return re.sub(r"\s+", " ", match.group(1)).strip() if match else ""


def scan(hosts, fetch, connect=None, workers=DEFAULT_WORKERS,
         connect_timeout=DEFAULT_CONNECT_TIMEOUT, on_progress=None,
         should_stop=None, passes=2):
    connect = connect or (lambda host: tcp_open(host, 80, connect_timeout))
    found = []
    done = 0
    total = len(hosts)

    def check(host):
        if should_stop and should_stop():
            return None
        if not connect(host):
            return None
        body = fetch(host)
        if not body:
            return None
        score, markers = webman_score(body)
        if score < 5:
            return None
        return Candidate(host, score, markers, _title_of(body))

    with concurrent.futures.ThreadPoolExecutor(
            max_workers=max(1, min(workers, total or 1))) as pool:
        futures = {pool.submit(check, host): host for host in hosts}
        for future in concurrent.futures.as_completed(futures):
            done += 1
            try:
                candidate = future.result()
            except Exception:
                candidate = None
            if candidate:
                found.append(candidate)
            if on_progress:
                on_progress(done, total, len(found))

    if not found and passes > 1 and hosts and not (should_stop
                                                   and should_stop()):
        return scan(hosts, fetch, connect=connect, workers=workers,
                    connect_timeout=connect_timeout, on_progress=on_progress,
                    should_stop=should_stop, passes=passes - 1)

    found.sort(key=lambda item: (-item.score, item.address))
    return found


def describe_outcome(candidates):
    if len(candidates) == 1:
        return "one", f"Found a PS3 at {candidates[0].address}."
    if candidates:
        return "several", (f"Found {len(candidates)} devices that look like a "
                           f"PS3. Pick the right one from the list.")
    return "none", (
        "No PS3 found on this network. Check it is switched on, that it is at "
        "the XMB rather than in a game, that webMAN is running, and that it is "
        "plugged into the same router as this PC. If you know the console's IP "
        "address you can type it in instead.")
