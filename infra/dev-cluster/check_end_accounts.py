"""Ending a person's account on a node, against a real scheduler: the commands Simkivo runs on
Azure CycleCloud nodes (simkivo_cloud.azure.node_users) on a dev cluster.

alice has a running job, a held job and a background process; the shared account has a job of its
own. Afterwards nothing of alice's is left and the shared account's job still runs.

    uv run python infra/dev-cluster/check_end_accounts.py slurm|pbs [container]
"""

import subprocess
import sys

from simkivo_cloud.azure.node_users import (
    cancel_jobs_command,
    closed_command,
    end_processes_command,
)

kind = sys.argv[1]
container = sys.argv[2] if len(sys.argv) > 2 else f"dev-cluster-{kind}-1"
SUBMIT, HELD, LIST = {
    "slurm": ("sbatch -n1 --mem=100 -o /dev/null --wrap 'sleep 600'",) * 2 + ("squeue -h -o %i -u",),
    "pbs": ("echo 'sleep 600' | qsub -l select=1:ncpus=1 -o /dev/null -e /dev/null",) * 2 + ("qselect -u",),
}[kind]
HELD = HELD.replace("sbatch", "sbatch --hold").replace("qsub", "qsub -h")


def run(command: str, user: str = "root", check: bool = True) -> str:
    """In a login shell, as Simkivo's SSH transport does."""
    r = subprocess.run(["docker", "exec", "-u", user, "-w", "/tmp", container, "bash", "-lc", command],
                       text=True, capture_output=True, check=False)
    if r.returncode and check:
        sys.exit(f"FAIL  exit {r.returncode}: {r.stdout}{r.stderr}\n{command}")
    return r.stdout


def ok(cond: bool, what: str) -> None:
    print(("ok    " if cond else "FAIL  ") + what)
    if not cond:
        sys.exit(1)


run(SUBMIT, "hpcuser")
run(SUBMIT, "alice")
run(HELD, "alice")
run("nohup setsid sleep 601 >/dev/null 2>&1 &", "alice")
try:
    run("for i in $(seq 30); do [ $(pgrep -c -f 'sleep 600') -ge 2 ] && exit 0; sleep 1; done; exit 1")
    ok(len(run(f"{LIST} alice").split()) == 2 and "sleep" in run("pgrep -a -u alice"), "alice has jobs and a process")
    run("usermod -s /usr/sbin/nologin alice")
    for command in (closed_command("alice"), cancel_jobs_command("alice"), end_processes_command("alice")):
        run(command)
    ok(not run(f"{LIST} alice").split(), "her jobs are gone, the held one too")
    ok(not run("ps -o stat= -u alice | grep -v '^Z' || true").strip(), "her processes are gone")
    ok(len(run(f"{LIST} hpcuser").split()) == 1 and "sleep 600" in run("pgrep -a -u hpcuser"),
       "the shared account's job still runs")
    for command in (cancel_jobs_command("alice"), end_processes_command("alice"),
                    cancel_jobs_command("nobody_here"), end_processes_command("nobody_here")):
        run(command)
    ok(True, "repeating it is harmless")
finally:
    run("usermod -s /bin/bash alice", check=False)  # must not hide why a check failed
    run(cancel_jobs_command("hpcuser"), check=False)
print("all checks passed")
