"""Tender Desk — the reviewer console.

A thin HTTP layer over `core` and `pipeline`. It adds no decision logic of
its own: everything it shows comes from the same code the CLI runs, which
is why the console and the measured run can never disagree.
"""
