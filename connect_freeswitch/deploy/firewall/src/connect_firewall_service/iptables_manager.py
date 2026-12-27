"""Build and reset the `connect_fw_voip` iptables/ip6tables chains.

Each address family gets its own copy of the chain: `iptables` matches
the base-named ipsets, `ip6tables` matches their "6"-suffixed inet6
twins. The chain evaluates the six ipsets in order plus kernel-level
User-Agent string matches, then defaults to ACCEPT. The whole bring-up
is idempotent — we drop our old INPUT references first, flush the chain
(creating it if needed) and re-add everything.

When ip6tables is unavailable (missing binary, or a kernel booted with
ipv6.disable=1) the IPv6 family is skipped with an error log and the
service keeps protecting IPv4 — no configuration flag involved.
"""
import logging
import shlex
import subprocess

from .constants import (
    IPSET_AUTHENTICATED,
    IPSET_BANNED,
    IPSET_BLACKLIST,
    IPSET_EXPIRE_LONG,
    IPSET_EXPIRE_SHORT,
    IPSET_WHITELIST,
    IPTABLES_CHAIN,
    IPV6_SET_SUFFIX,
    UA_BLACKLIST,
)

logger = logging.getLogger(__name__)

# Evaluation order of the ipsets inside the chain (base names; the
# ip6tables copy appends IPV6_SET_SUFFIX to each).
_SET_RULES = (
    (IPSET_WHITELIST, "ACCEPT"),
    (IPSET_BLACKLIST, "DROP"),
    (IPSET_AUTHENTICATED, "ACCEPT"),
    (IPSET_BANNED, "DROP"),
    (IPSET_EXPIRE_SHORT, "ACCEPT"),
    (IPSET_EXPIRE_LONG, "DROP"),
)

# (binary, ipset name suffix) per address family.
FAMILIES = (
    ("iptables", ""),
    ("ip6tables", IPV6_SET_SUFFIX),
)


def _run(args: list[str], *, check: bool = False) -> subprocess.CompletedProcess:
    # Wait for the xtables lock: Docker and other firewall tools share it.
    res = subprocess.run(
        [args[0], "-w", "5", *args[1:]], check=False, text=True, capture_output=True,
    )
    if check and res.returncode != 0:
        # CalledProcessError would hide the reason printed on stderr.
        raise RuntimeError("{} failed: {}".format(" ".join(args), res.stderr.strip()))
    return res


def _family_available(binary: str) -> bool:
    """True when the binary exists and the kernel accepts its table."""
    try:
        res = _run([binary, "-L", "INPUT", "-n"])
    except FileNotFoundError:
        logger.error("%s binary not found — skipping this address family", binary)
        return False
    if res.returncode != 0:
        logger.error(
            "%s unusable (%s) — skipping this address family",
            binary, res.stderr.strip(),
        )
        return False
    return True


def _owned_hooks(listing: str) -> list[list[str]]:
    """Our INPUT rules from ``-S INPUT`` output, split into arguments."""
    hooks = []
    for line in listing.splitlines():
        rule = shlex.split(line)
        if rule[:2] != ["-A", "INPUT"] or rule[-2:] != ["-j", IPTABLES_CHAIN]:
            continue
        if "--dports" in rule and "multiport" in rule:
            hooks.append(rule)
    return hooks


def _detach_input(binary: str) -> None:
    """Remove only our own hooks, including stale or duplicated port lists."""
    rules = _run([binary, "-S", "INPUT"], check=True)
    for rule in _owned_hooks(rules.stdout):
        _run([binary, "-D", *rule[1:]], check=True)


def hooks_installed(tcp_ports: str, udp_ports: str) -> bool:
    """False when another tool flushed our INPUT hooks from a usable family."""
    expected = bool(tcp_ports) + bool(udp_ports)
    for binary, _set_suffix in FAMILIES:
        try:
            rules = _run([binary, "-S", "INPUT"])
        except FileNotFoundError:
            continue
        if rules.returncode == 0 and len(_owned_hooks(rules.stdout)) < expected:
            logger.warning("%s hooks are missing", binary)
            return False
    return True


def _ensure_chain(binary: str) -> None:
    """Create the chain or flush it if it already exists."""
    res = _run([binary, "-F", IPTABLES_CHAIN])
    if res.returncode != 0:
        # Chain probably doesn't exist yet.
        _run([binary, "-N", IPTABLES_CHAIN], check=False)


def _attach_input(binary: str, tcp_ports: str, udp_ports: str) -> None:
    for proto, ports in (("tcp", tcp_ports), ("udp", udp_ports)):
        if not ports:
            continue
        _run([
            binary, "-I", "INPUT",
            "-p", proto, "-m", "multiport", "--dports", ports,
            "-j", IPTABLES_CHAIN,
        ], check=True)


def _populate_chain(binary: str, set_suffix: str) -> list[str]:
    """Fill the chain with the policy rules in order; return any errors."""
    rules = [
        ["-m", "set", "--match-set", set_name + set_suffix, "src", "-j", target]
        for set_name, target in _SET_RULES
    ]
    rules += [
        ["-m", "string", "--string", ua, "--algo", "bm", "--to", "65535", "-j", "DROP"]
        for ua in UA_BLACKLIST
    ]
    rules.append(["-j", "ACCEPT"])
    errors = []
    for rule in rules:
        res = _run([binary, "-A", IPTABLES_CHAIN, *rule])
        if res.returncode != 0:
            errors.append("{} {}: {}".format(binary, " ".join(rule), res.stderr.strip()))
    return errors


def apply_baseline(tcp_ports: str, udp_ports: str) -> None:
    """Idempotently install (or re-install) both chains and INPUT hooks."""
    # Validate both lists before removing a previously working hook.
    # Multiport accepts 15 slots, with each inclusive range taking two.
    for ports in (tcp_ports, udp_ports):
        if not ports:
            continue
        slots = 0
        for item in ports.split(","):
            bounds = item.split(":")
            slots += len(bounds)
            if slots > 15 or len(bounds) > 2 or any(
                not port.isascii() or not port.isdecimal() or not 1 <= int(port) <= 65535
                for port in bounds
            ) or int(bounds[0]) > int(bounds[-1]):
                raise ValueError("Invalid multiport list")
    errors = []
    for binary, set_suffix in FAMILIES:
        if not _family_available(binary):
            if not set_suffix:
                # Only IPv6 is optional.
                errors.append("iptables is unusable")
            continue
        _detach_input(binary)
        _ensure_chain(binary)
        errors += _populate_chain(binary, set_suffix)
        _attach_input(binary, tcp_ports, udp_ports)
        logger.info(
            "%s chain %s installed (tcp=%s udp=%s)",
            binary, IPTABLES_CHAIN, tcp_ports, udp_ports,
        )
    if errors:
        # Rules that did load stay active; report the gap so the caller retries.
        raise RuntimeError("Incomplete firewall chain: " + "; ".join(errors))


def teardown() -> None:
    """Remove service-owned INPUT hooks when the operator disables filtering."""
    ipv4_available = True
    for binary, set_suffix in FAMILIES:
        if not _family_available(binary):
            if not set_suffix:
                ipv4_available = False
            continue
        _detach_input(binary)
    if not ipv4_available:
        # Hooks may still be active; report it so the caller retries.
        raise RuntimeError("Cannot remove firewall rules: iptables is unusable")
