"""Print this machine's address on the local network, for `make lan` (SPEC §4.1).

Asks the operating system which interface it would use to reach a public address. Connecting a
UDP socket sends no packet, so this works offline as long as a default route exists. Prints
nothing and exits 1 when there is no such interface; `make lan LAN_IP=<address>` overrides it.
"""

import socket
import sys

TEST_NET = ("192.0.2.1", 9)  # TEST-NET-1 (RFC 5737): routable in principle, never used


def lan_ip() -> str | None:
    """Return the IPv4 address of the interface with the default route, or None."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        try:
            sock.connect(TEST_NET)
        except OSError:
            return None
        address: str = sock.getsockname()[0]
    return None if address.startswith(("127.", "0.")) else address


if __name__ == "__main__":
    found = lan_ip()
    if found is None:
        sys.exit(1)
    print(found)
