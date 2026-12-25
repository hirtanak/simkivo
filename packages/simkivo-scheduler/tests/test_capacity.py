"""What a cluster can take now: parsing sinfo / pbsnodes / kubectl output into nodes and free CPUs."""

import json

from simkivo_scheduler.adapters.kubernetes import kube_capacity
from simkivo_scheduler.adapters.pbs import parse_pbsnodes
from simkivo_scheduler.adapters.slurm import parse_sinfo_nodes
from simkivo_scheduler.models import Capacity, NodeLoad


def test_sinfo_nodes_one_row_per_node():
    text = ("slurm-dev|idle|0/12/0/12\n"
            "n1|mixed|6/10/0/16\n"
            "n1|mixed|6/10/0/16\n"        # the same node in a second partition
            "n2|down*|0/0/16/16\n"
            "n3|idle~|0/16/0/16\n"        # powered off, boots for a job
            "n4|drained|0/0/16/16\n")
    nodes = {n.name: n for n in parse_sinfo_nodes(text)}
    assert set(nodes) == {"slurm-dev", "n1", "n2", "n3", "n4"}
    assert nodes["slurm-dev"].up and nodes["slurm-dev"].free_cpus == 12
    assert nodes["n1"].free_cpus == 10 and nodes["n1"].cpus == 16
    assert not nodes["n2"].up and nodes["n2"].free_cpus == 0
    assert nodes["n3"].up
    assert not nodes["n4"].up


def test_pbsnodes_json():
    # pbsnodes -aF json from the dev PBS container (abridged)
    text = json.dumps({"pbs_version": "23.06.06", "nodes": {
        "pbs-dev": {"state": "free", "pcpus": 12, "resources_available": {"ncpus": 4}, "resources_assigned": {}},
        "n2": {"state": "job-busy", "resources_available": {"ncpus": 8}, "resources_assigned": {"ncpus": 8}},
        "n3": {"state": "down,offline", "resources_available": {"ncpus": 8}, "resources_assigned": {}}}})
    nodes = {n.name: n for n in parse_pbsnodes(text)}
    assert nodes["pbs-dev"].up and nodes["pbs-dev"].free_cpus == 4
    assert nodes["n2"].up and nodes["n2"].free_cpus == 0
    assert not nodes["n3"].up


def _node(name, cpu, ready=True, taints=(), unschedulable=False):
    return {"metadata": {"name": name}, "spec": {"taints": list(taints), "unschedulable": unschedulable},
            "status": {"allocatable": {"cpu": cpu},
                       "conditions": [{"type": "Ready", "status": "True" if ready else "False"}]}}


def _pod(node, cpu, phase="Running"):
    return {"spec": {"nodeName": node, "containers": [{"resources": {"requests": {"cpu": cpu}}}]},
            "status": {"phase": phase}}


def test_kubernetes_nodes_minus_requests():
    nodes = [_node("cp", "4", taints=[{"key": "node-role.kubernetes.io/control-plane", "effect": "NoSchedule"}]),
             _node("w1", "16"), _node("w2", "15800m"), _node("w3", "16", ready=False)]
    pods = [_pod("w1", "15200m"), _pod(None, "15200m", phase="Pending")]
    cap = kube_capacity(nodes, pods, tolerations=[])
    by = {n.name: n for n in cap.nodes}
    assert not by["cp"].up and by["cp"].state == "tainted"
    assert by["w1"].free_cpus == 16 - 15.2
    assert not by["w3"].up
    assert cap.pending_jobs == 1 and cap.complete
    # 8 ranks at 1.9 CPUs: only w2 can start one now
    assert cap.free_ranks(1.9, per_node=8) == [8, 0]
    assert cap.fits(8, 1.9, per_node=8) and not cap.fits(16, 1.9, per_node=8)
    tolerated = kube_capacity(nodes, pods, tolerations=[{"operator": "Exists"}])
    assert {n.name: n for n in tolerated.nodes}["cp"].up


def test_kubernetes_without_the_right_to_list_nodes():
    cap = kube_capacity(None, [_pod("um890-01-k8s", "15200m")], tolerations=[], fallback=(2, 15.2))
    assert not cap.complete and "settings" in cap.note
    assert sorted(n.free_cpus for n in cap.nodes) == [0.0, 15.2]


def test_fits_spreads_ranks_evenly():
    cap = Capacity(nodes=[NodeLoad(name=f"n{i}", up=True, cpus=8, free_cpus=f) for i, f in enumerate((8, 8, 3))])
    assert cap.fits(16, per_node=8)          # 2 x 8
    assert not cap.fits(24, per_node=8)      # 3 x 8, one node has only 3
    assert cap.fits(9, per_node=4)           # 3 x 3 on nodes capped at 4
    assert not cap.fits(12, per_node=4)      # 3 x 4, one node has only 3
