#!/usr/bin/env python3
"""Add all front-panel ports at once (no per-port wait) after a completed load: ports_after.py <prog> 128,136,60"""
import sys, fpc
errs = []
n = fpc.replay_ports(sys.argv[1], sys.argv[2], errs)
print({"ports_added": n, "errors": errs})
