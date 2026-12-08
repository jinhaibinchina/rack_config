#!/usr/bin/env python3
"""Export an OPC UA server address space to CSV/JSONL for HMI variable binding.

Uses asyncua (pip install asyncua). No license or registration required.

Examples:
  python export_nodes.py -u opc.tcp://192.168.1.10:4840 -o nodes.csv
  python export_nodes.py -u opc.tcp://localhost:4840 -ns 2 -o nodes.csv --values
  python export_nodes.py -u opc.tcp://localhost:4840 -o nodes.jsonl -f jsonl
"""

import argparse
import asyncio
import csv
import json
import sys

from asyncua import Client, ua
from asyncua.common.node import Node


def node_class_name(node: Node) -> str:
    try:
        return node.get_node_class().name
    except Exception:
        return ""


async def safe_attr(node: Node, attr):
    try:
        return await node.get_attribute(attr)
    except Exception:
        return None


async def export_node(node: Node, browse_path: str, args, rows: list):
    try:
        node_id = node.nodeid.to_string()
    except Exception:
        return

    if args.ns is not None and not node_id.startswith(f"ns={args.ns};"):
        return

    attrs = await asyncio.gather(
        safe_attr(node, ua.AttributeIds.BrowseName),
        safe_attr(node, ua.AttributeIds.DisplayName),
        safe_attr(node, ua.AttributeIds.DataType),
        safe_attr(node, ua.AttributeIds.ValueRank),
        safe_attr(node, ua.AttributeIds.AccessLevel),
        safe_attr(node, ua.AttributeIds.Description),
    )
    browse_name, display_name, data_type, value_rank, access_level, description = attrs

    def text_of(v):
        return v.Text if hasattr(v, "Text") else (str(v) if v is not None else "")

    value = ""
    if args.values:
        try:
            v = await node.read_value()
            value = str(v)
        except Exception as e:
            value = f"<ERR: {type(e).__name__}>"

    row = {
        "NodeId": node_id,
        "BrowsePath": browse_path,
        "BrowseName": text_of(browse_name),
        "DisplayName": text_of(display_name),
        "NodeClass": node_class_name(node),
        "DataType": str(data_type) if data_type is not None else "",
        "ValueRank": value_rank if value_rank is not None else "",
        "AccessLevel": str(access_level) if access_level is not None else "",
        "Description": text_of(description),
        "Value": value,
    }
    rows.append(row)

    if args.max_nodes and len(rows) >= args.max_nodes:
        return

    try:
        children = await node.get_children()
    except Exception:
        return

    for child in children:
        if args.max_nodes and len(rows) >= args.max_nodes:
            break
        try:
            bn = await child.read_browse_name()
            name = bn.Name
        except Exception:
            name = "?"
        next_path = f"{browse_path}/{name}" if browse_path else name
        await export_node(child, next_path, args, rows)


async def main_async(args):
    rows = []
    async with Client(url=args.url) as client:
        if args.username:
            await client.set_user(args.username)
        if args.password:
            await client.set_password(args.password)
        if args.security and args.cert:
            # e.g. --security Basic256Sha256 --cert cert.der --key key.pem
            from asyncua.crypto.security_policies import SecurityPolicyBasic256Sha256
            await client.set_security(
                SecurityPolicyBasic256Sha256,
                certificate=args.cert,
                private_key=args.key,
                server_certificate=args.server_cert,
            )
        root = client.nodes.root
        start = root
        if args.start_node:
            start = client.get_node(args.start_node)
        await export_node(start, "", args, rows)

    if args.format == "jsonl":
        with open(args.out, "w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
    else:
        with open(args.out, "w", newline="", encoding="utf-8-sig") as f:
            fields = ["NodeId", "BrowsePath", "BrowseName", "DisplayName",
                      "NodeClass", "DataType", "ValueRank", "AccessLevel",
                      "Description", "Value"]
            writer = csv.DictWriter(f, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)

    print(f"Exported {len(rows)} nodes to {args.out}")


def parse_args():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("-u", "--url", required=True, help="opc.tcp://host:4840")
    p.add_argument("-o", "--out", default="nodes.csv", help="Output file")
    p.add_argument("-f", "--format", choices=["csv", "jsonl"], default="csv")
    p.add_argument("-ns", type=int, default=None, help="Only export this namespace index")
    p.add_argument("--start-node", default=None, help="Start NodeId, e.g. ns=2;i=1")
    p.add_argument("--values", action="store_true", help="Also read current values")
    p.add_argument("--max-nodes", type=int, default=0, help="Safety limit (0 = unlimited)")
    p.add_argument("--username", default=None)
    p.add_argument("--password", default=None)
    p.add_argument("--security", default=None, help="Security policy, e.g. Basic256Sha256")
    p.add_argument("--cert", default=None, help="Client certificate .der")
    p.add_argument("--key", default=None, help="Client private key .pem")
    p.add_argument("--server-cert", default=None, help="Server certificate .der")
    return p.parse_args()


if __name__ == "__main__":
    args = parse_args()
    try:
        asyncio.run(main_async(args))
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as e:
        print(f"ERROR: {type(e).__name__}: {e}", file=sys.stderr)
        sys.exit(1)
