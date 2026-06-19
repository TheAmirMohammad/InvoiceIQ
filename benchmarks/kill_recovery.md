# Kill-recovery demo (self-measured)

Command: `uv run python benchmarks/kill_recovery.py` (SQLite, lease 2s, stub model, one laptop).
Worker 1 is SIGKILLed while holding the parse job; worker 2 starts and finishes the document
after the lease expires.

```
{'doc': '1c6788ae-5729-4c3d-a3fd-04450d1d0af1', 'worker1_midflight': ('uploaded', 'running', 1), 'after_sigkill': ('uploaded', 'running', 1), 'after_second_worker': ('approved', 'done', 2), 'recovery_seconds': 2.0}
```
