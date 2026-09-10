#!/usr/bin/env python3
import ipaddress, pathlib, sys

def resolve(hca, address):
    port = pathlib.Path('/sys/class/infiniband') / hca / 'ports/1'
    target = ipaddress.IPv4Address(address)
    for gid_path in sorted((port / 'gids').iterdir(), key=lambda p: int(p.name)):
        try:
            kind = (port / 'gid_attrs/types' / gid_path.name).read_text().strip()
            gid = ipaddress.IPv6Address(gid_path.read_text().strip())
        except OSError:
            continue
        if kind == 'RoCE v2' and gid.ipv4_mapped == target:
            return gid_path.name
    raise SystemExit(f'no IPv4 RoCE v2 GID for {address} on {hca}')

first = resolve(sys.argv[1], sys.argv[2])
second = resolve(sys.argv[3], sys.argv[4])
if first != second:
    raise SystemExit('RoCE rails have different GID indexes')
print(first)
