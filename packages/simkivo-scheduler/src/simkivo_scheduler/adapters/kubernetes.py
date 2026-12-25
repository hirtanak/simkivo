"""Kubernetes as a scheduler: every run is a batch/v1 Job with one pod per node.

`kubectl` runs on the submission host (reached over SSH like a login node), which mounts the same
shared volume as the pods, at the same path. So the job directory, its script and its output work
as with Slurm and PBS, and nothing of Simkivo stays running on the compute nodes.

A job over several nodes is an Indexed Job with one pod on each. Its first pod runs the commands; MPI
reaches the others through the shared volume (templates/kubernetes.sh.j2), without sshd or an operator.
Kubernetes places pods one by one, so two such jobs could each hold a node the other needs. They are
therefore created suspended and started one after the other: the next when the one before has all its nodes.
"""

from __future__ import annotations

import asyncio
import json
import re
import secrets
import shlex
import time
from typing import Any

from ..config import KubeAccess, KubernetesConfig
from ..models import Capacity, JobSpec, JobState, JobStatus, NodeLoad, SubmittedJob
from .base import SchedulerAdapter, _env, safe_name, shell_path

JOB_LABEL = "batch.kubernetes.io/job-name"
INDEX_ANNOTATION = "batch.kubernetes.io/job-completion-index"
WORKDIR_ANNOTATION = "simkivo/workdir"
KEEP_FINISHED_S = 7 * 86400  # finished Jobs stay readable (API down, restarts), then Kubernetes deletes them
CANCEL_MARK = ".simkivo-cancelled"
MULTI_LABEL = "simkivo/multi-node"
GATHER_S = 3600  # the first pods of a job over several nodes wait this long for the last one
_OVER = {"Complete", "Failed", "SuccessCriteriaMet", "FailureTarget"}

# waiting reasons of a container that cannot start without someone changing something
_START_TROUBLE = {"ImagePullBackOff", "ErrImagePull", "InvalidImageName", "ErrImageNeverPull",
                  "CreateContainerConfigError", "CreateContainerError", "RunContainerError"}


def kubectl(k: KubeAccess, namespaced: bool = True) -> str:
    """The command prefix on the submission host."""
    out = "kubectl --request-timeout=30s"
    if k.kubeconfig:
        out += f" --kubeconfig {shell_path(k.kubeconfig)}"
    if k.context:
        out += f" --context {shlex.quote(k.context)}"
    return out + (f" -n {shlex.quote(k.namespace)}" if namespaced and k.namespace else "")


def walltime_to_seconds(text: str) -> int:
    from ..discover import walltime_seconds
    s = walltime_seconds(text)
    if not s:
        raise ValueError(f"walltime {text!r}: use HH:MM:SS")
    return s


def memory_quantity(text: str) -> str:
    """"8gb" | "8G" | "8000M" (binary units, as Slurm and PBS mean them) | "8Gi" -> "8Gi"."""
    m = re.fullmatch(r"(\d+)\s*([kmgt]?)(i|b)?", text.strip().lower())
    if not m:
        raise ValueError(f"memory {text!r}: use for example 8G")
    return m.group(1) + (m.group(2).upper() + "i" if m.group(2) else "Mi")


def memory_mb(quantity: str) -> int:
    """"61234Ki" | "8Gi" | "1000000000" -> MiB."""
    m = re.fullmatch(r"(\d+)(Ki|Mi|Gi|Ti|k|M|G|T)?", str(quantity))
    if not m:
        return 0
    scale = {None: 1, "Ki": 2**10, "Mi": 2**20, "Gi": 2**30, "Ti": 2**40, "k": 1e3, "M": 1e6, "G": 1e9, "T": 1e12}
    return int(int(m.group(1)) * scale[m.group(2)] / 2**20)


def cpu_count(quantity: Any) -> float:
    t = str(quantity)
    return float(t[:-1]) / 1000 if t.endswith("m") else float(t or 0)


class KubernetesAdapter(SchedulerAdapter):
    kind = "kubernetes"
    template = "kubernetes.sh.j2"
    ARRAY_TTL_S = 3.0  # the runs of one array share one query per poll

    def __init__(self, transport, cluster_name: str, workdir_root: str, cfg: Any = None) -> None:
        super().__init__(transport, cluster_name, workdir_root, cfg)
        self.k: KubernetesConfig = cfg.kubernetes
        self.cfg = cfg
        self._seen: dict[str, tuple[float, dict | None, list[dict]]] = {}
        self._cancelled: set[str] = set()
        self._sizes: tuple[float, list[float]] = (float("-inf"), [])
        self._turns = asyncio.Lock()
        self._turns_at = float("-inf")

    # --- submission ------------------------------------------------------------------------

    def object_name(self, spec: JobSpec) -> str:
        base = re.sub(r"[^a-z0-9-]+", "-", safe_name(spec.name).lower()).strip("-")[:40].rstrip("-")
        return f"{base or 'job'}-{secrets.token_hex(3)}"

    def manifest(self, spec: JobSpec, workdir: str, name: str) -> dict[str, Any]:
        k, res = self.k, spec.resources
        if res.nodes > 1 and spec.array_size:
            raise ValueError("a Kubernetes job array runs each element on one node: submit the elements one by one")
        milli = round(res.ntasks_per_node * res.cpus_per_task * k.cpus_per_rank * 1000)
        # requests = limits: the job gets whole CPUs and is never squeezed by its neighbours
        size = {"cpu": f"{milli}m", **({"memory": memory_quantity(res.memory)} if res.memory else {})}
        labels = {"app.kubernetes.io/managed-by": "simkivo", **({MULTI_LABEL: "true"} if res.nodes > 1 else {})}
        pod: dict[str, Any] = {
            "restartPolicy": "Never",
            # on the pod, not on the Job: the Job's clock also counts waiting for a node
            "activeDeadlineSeconds": walltime_to_seconds(res.walltime),
            "automountServiceAccountToken": False,
            "enableServiceLinks": False,
            "terminationGracePeriodSeconds": 5,
            "securityContext": {
                **({"runAsUser": k.run_as_user, "runAsNonRoot": True} if k.run_as_user is not None else {}),
                **({"runAsGroup": k.run_as_group} if k.run_as_group is not None else {}),
                "seccompProfile": {"type": "RuntimeDefault"}},
            "containers": [{
                "name": "solver", "image": k.image, "imagePullPolicy": k.image_pull_policy,
                "command": ["/bin/bash", f"{workdir}/{self.script_name}"],
                "env": [{"name": "SIMKIVO_NODE", "valueFrom": {"fieldRef": {"fieldPath": "spec.nodeName"}}}],
                "resources": {"requests": size, "limits": size},
                "securityContext": {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}},
                "volumeMounts": [{"name": "shared", "mountPath": k.mount_path},
                                 {"name": "shm", "mountPath": "/dev/shm"}]}],
            "volumes": [{"name": "shared", "persistentVolumeClaim": {"claimName": k.pvc}},
                        # MPI ranks talk through /dev/shm; a container's default is 64 MB
                        {"name": "shm", "emptyDir": {"medium": "Memory"}}],
            **({"nodeSelector": k.node_selector} if k.node_selector else {}),
            **({"tolerations": k.tolerations} if k.tolerations else {}),
            **({"priorityClassName": k.priority_class} if k.priority_class else {}),
            **({"imagePullSecrets": [{"name": k.image_pull_secret}]} if k.image_pull_secret else {}),
        }
        job: dict[str, Any] = {"backoffLimit": 0, "ttlSecondsAfterFinished": KEEP_FINISHED_S,
                               "template": {"metadata": {"labels": labels}, "spec": pod}}
        if spec.array_size:
            # each index fails on its own; the others keep running
            del job["backoffLimit"]
            job |= {"completionMode": "Indexed", "completions": spec.array_size, "backoffLimitPerIndex": 0,
                    "maxFailedIndexes": spec.array_size,
                    "parallelism": min(spec.array_max_parallel or spec.array_size, spec.array_size)}
        if res.nodes > 1:
            # one pod per node; the job ends with its first pod, or when any pod fails
            job |= {"completionMode": "Indexed", "completions": res.nodes, "parallelism": res.nodes, "suspend": True,
                    "successPolicy": {"rules": [{"succeededIndexes": "0"}]}}
            # the script stops the commands at the walltime, counted from when all pods are there
            pod["activeDeadlineSeconds"] += GATHER_S + 60
            pod["affinity"] = {"podAntiAffinity": {"requiredDuringSchedulingIgnoredDuringExecution": [
                {"labelSelector": {"matchLabels": {JOB_LABEL: name}}, "topologyKey": "kubernetes.io/hostname"}]}}
            pod["containers"][0]["env"].append(
                {"name": "SIMKIVO_POD_IP", "valueFrom": {"fieldRef": {"fieldPath": "status.podIP"}}})
        return {"apiVersion": "batch/v1", "kind": "Job", "spec": job,
                "metadata": {"name": name, "labels": labels, "annotations": {WORKDIR_ANNOTATION: workdir}}}

    def render(self, spec: JobSpec, workdir: str) -> str:
        return _env.get_template(self.template).render(
            job=spec, res=spec.resources, workdir=workdir, gather_s=GATHER_S,
            walltime_s=walltime_to_seconds(spec.resources.walltime))

    async def submit(self, spec: JobSpec, workdir: str | None = None) -> SubmittedJob:
        workdir = workdir or await self.prepare_workdir(spec)
        name = self.object_name(spec)
        manifest = self.manifest(spec, workdir, name)
        script_path = f"{workdir}/{self.script_name}"
        await self.transport.write_text(script_path, self.render(spec, workdir), mode=0o755)
        await self.transport.write_text(f"{workdir}/job.json", json.dumps(manifest, indent=1))
        out = await self.transport.run(f"cd {shlex.quote(workdir)} && {self.submit_command('job.json')}")
        job_id = self.parse_submit(out.stdout)
        if spec.resources.nodes > 1 and (why := await self._start_next(force=True)):
            await self.cancel(job_id)
            raise RuntimeError(f"cannot start jobs over several nodes: {why} (the account needs the right to patch "
                               "jobs: apply the current infra/k8s/simkivo.yaml)")
        return SubmittedJob(job_id=job_id, cluster=self.cluster_name,
                            workdir=workdir, script_path=script_path)

    async def _start_next(self, force: bool = False) -> str | None:
        """Start the oldest suspended job over several nodes, unless one still waits for its nodes.
        Returns why that was refused. Asking the same of two Simkivo processes at once is harmless."""
        async with self._turns:
            if not force and time.monotonic() - self._turns_at < self.ARRAY_TTL_S:
                return None
            self._turns_at = time.monotonic()
            out = await self.transport.run(f"{kubectl(self.k)} get jobs -l {MULTI_LABEL}=true -o json", check=False)
            try:
                jobs = [j for j in json.loads(out.stdout)["items"] if not j["metadata"].get("deletionTimestamp")
                        and not _OVER & _conditions(j).keys()]
            except (ValueError, KeyError):
                return None  # the API did not answer: the next poll asks again
            if any(not j["spec"].get("suspend") and j["status"].get("ready", 0) < j["spec"]["parallelism"] for j in jobs):
                return None
            waiting = sorted((j["metadata"]["creationTimestamp"], j["metadata"]["name"]) for j in jobs
                             if j["spec"].get("suspend"))
            if not waiting:
                return None
            out = await self.transport.run(f"{kubectl(self.k)} patch job {shlex.quote(waiting[0][1])} --type=merge "
                                           """-p '{"spec":{"suspend":false}}'""", check=False)
            return (out.stderr.strip().splitlines() or ["kubectl patch failed"])[-1][:300] \
                if out.returncode and "orbidden" in out.stderr else None

    def submit_command(self, script: str) -> str:
        return f"{kubectl(self.k)} create -f {shlex.quote(script)} -o name"

    def parse_submit(self, stdout: str) -> str:
        return stdout.strip().splitlines()[-1].split("/")[-1].strip()  # "job.batch/<name>"

    def array_element(self, array_id: str, index: int) -> str:
        return f"{array_id}:{index}"

    # --- state -------------------------------------------------------------------------------

    async def _read(self, name: str, ttl: float = 0.0) -> tuple[dict | None, list[dict]] | None:
        """The Job (None = it is gone) and its pods; None when the API did not answer."""
        now = time.monotonic()
        hit = self._seen.get(name)
        if hit and now - hit[0] < ttl:
            return hit[1], hit[2]
        q = shlex.quote(name)
        out = await self.transport.run(
            f"{kubectl(self.k)} get job {q} --ignore-not-found -o json && echo __pods__ && "
            f"{kubectl(self.k)} get pods -l {JOB_LABEL}={q} -o json", check=False)
        if out.returncode or "__pods__" not in out.stdout:
            return None
        job, pods = out.stdout.split("__pods__\n", 1)
        job = job[job.index("{"):] if "{" in job else ""
        data = (json.loads(job) if job.strip() else None, json.loads(pods).get("items", []))
        if ttl:
            self._seen[name] = (now, *data)
        return data

    async def status(self, job_id: str) -> JobStatus:
        name, _, index = job_id.partition(":")
        data = await self._read(name, self.ARRAY_TTL_S if index else 0.0)
        if data is None:
            return JobStatus(job_id=job_id, state=JobState.UNKNOWN, raw_state="the Kubernetes API did not answer",
                             reason="no_answer", detail="the Kubernetes API does not answer")
        job, pods = data
        if job_id in self._cancelled:
            return JobStatus(job_id=job_id, state=JobState.CANCELLED, raw_state="Deleted")
        if job is None:
            # only a cancellation deletes a Job before its time is up
            return JobStatus(job_id=job_id, state=JobState.CANCELLED, raw_state="Deleted")
        if not index and job["spec"].get("parallelism", 1) > 1:
            if job["spec"].get("suspend"):
                why = await self._start_next()
                return JobStatus(job_id=job_id, state=JobState.PENDING, raw_state="Suspended",
                                 detail=why or "a job over several nodes starts when the one before it has all its nodes")
            st = nodes_status(job_id, job, pods)
            if st.raw_state == "Unschedulable" and await self._too_large(job):
                st.reason = "unsatisfiable"
            return st
        if index:
            pods = [p for p in pods if p["metadata"].get("annotations", {}).get(INDEX_ANNOTATION) == index]
        pods.sort(key=lambda p: p["metadata"].get("creationTimestamp") or "")
        st = pod_status(job_id, pods[-1]) if pods else job_status(job_id, job, int(index) if index else None)
        if st.raw_state == "Unschedulable" and await self._too_large(job):
            st.reason = "unsatisfiable"
        return st

    async def _too_large(self, job: dict) -> bool:
        """Too few nodes could run this job even when empty. Unknown (no right to read nodes) = False."""
        now = time.monotonic()
        if now - self._sizes[0] > 300:
            sel = ",".join(f"{a}={b}" for a, b in self.k.node_selector.items())
            out = await self.transport.run(
                f"{kubectl(self.k, namespaced=False)} get nodes -o json" + (f" -l {shlex.quote(sel)}" if sel else ""),
                check=False)
            try:
                cpus = [cpu_count(n["status"]["allocatable"]["cpu"]) for n in json.loads(out.stdout)["items"]]
            except (ValueError, KeyError):
                cpus = []
            self._sizes = (now, cpus)
        need = job["spec"]["template"]["spec"]["containers"][0]["resources"]["requests"]["cpu"]
        return bool(self._sizes[1]) and \
            sum(c >= cpu_count(need) for c in self._sizes[1]) < (job["spec"].get("parallelism", 1) if MULTI_LABEL in
                                                                 job["metadata"].get("labels", {}) else 1)

    async def capacity(self) -> Capacity:
        """Nodes from the API (allocatable CPUs; not Ready, cordoned or tainted against our pods =
        not usable) minus the CPU requests of the namespace's pods. Without the right to list nodes,
        the nodes come from the cluster's settings (max_nodes x max_tasks_per_node ranks)."""
        sel = ",".join(f"{a}={b}" for a, b in self.k.node_selector.items())
        nodes_out = await self.transport.run(
            f"{kubectl(self.k, namespaced=False)} get nodes -o json" + (f" -l {shlex.quote(sel)}" if sel else ""),
            check=False)
        pods_out = await self.transport.run(
            f"{kubectl(self.k)} get pods -o json --field-selector=status.phase!=Succeeded,status.phase!=Failed")
        pods = json.loads(pods_out.stdout).get("items", [])
        nodes_json = None
        if not nodes_out.returncode:
            try:
                nodes_json = json.loads(nodes_out.stdout).get("items", [])
            except ValueError:
                nodes_json = None
        per_rank = self.k.cpus_per_rank
        size = (self.cfg.max_tasks_per_node or 1) * per_rank if self.cfg is not None else per_rank
        return kube_capacity(nodes_json, pods, self.k.tolerations,
                             fallback=(self.cfg.max_nodes or 1, size) if self.cfg is not None else (1, size))

    async def cancel(self, job_id: str) -> None:
        name, _, index = job_id.partition(":")
        q = shlex.quote(name)
        if not index:
            await self.transport.run(f"{kubectl(self.k)} delete job {q} --ignore-not-found --wait=false")
        else:
            # one element: a mark stops it when its turn comes; its pod is deleted if it has one
            data = await self._read(name)
            if data is None:
                raise RuntimeError("the Kubernetes API did not answer")
            if data[0] is not None:
                wd = data[0]["metadata"]["annotations"][WORKDIR_ANNOTATION]
                await self.transport.run(f"touch {shlex.quote(f'{wd}/d{int(index)}/{CANCEL_MARK}')}")
                sel = f"{JOB_LABEL}={name},batch.kubernetes.io/job-completion-index={int(index)}"
                await self.transport.run(f"{kubectl(self.k)} delete pod -l {shlex.quote(sel)} --ignore-not-found "
                                         "--wait=false")
        self._cancelled.add(job_id)


def _tolerated(taint: dict, tolerations: list[dict]) -> bool:
    for t in tolerations:
        if t.get("operator") == "Exists" and not t.get("key"):
            return True
        if t.get("key") == taint.get("key") and (t.get("operator") == "Exists" or t.get("value") == taint.get("value")) \
                and (not t.get("effect") or t.get("effect") == taint.get("effect")):
            return True
    return False


def kube_capacity(nodes: list[dict] | None, pods: list[dict], tolerations: list[dict],
                  fallback: tuple[int, float] = (1, 1.0)) -> Capacity:
    used: dict[str, float] = {}
    pending = 0
    for p in pods:
        req = sum(cpu_count(((c.get("resources") or {}).get("requests") or {}).get("cpu", 0))
                  for c in p.get("spec", {}).get("containers", []))
        node = p.get("spec", {}).get("nodeName")
        if node:
            used[node] = used.get(node, 0.0) + req
        elif p.get("status", {}).get("phase") == "Pending":
            pending += 1
    if nodes is None:
        count, cpus = fallback
        names = sorted(used)[:count]
        names += [f"node-{i + 1}" for i in range(count - len(names))]
        return Capacity(nodes=[NodeLoad(name=n, up=True, cpus=cpus, free_cpus=max(0.0, cpus - used.get(n, 0.0)))
                               for n in names], pending_jobs=pending, complete=False,
                        note="no right to list nodes: sizes from the cluster's settings, other namespaces not counted")
    out = []
    for n in nodes:
        name = n["metadata"]["name"]
        ready = any(c.get("type") == "Ready" and c.get("status") == "True"
                    for c in n.get("status", {}).get("conditions", []))
        blocked = [t for t in n.get("spec", {}).get("taints") or []
                   if t.get("effect") in ("NoSchedule", "NoExecute") and not _tolerated(t, tolerations)]
        cordoned = bool(n.get("spec", {}).get("unschedulable"))
        up = ready and not blocked and not cordoned
        cpus = cpu_count(n.get("status", {}).get("allocatable", {}).get("cpu", 0))
        state = "Ready" if up else "NotReady" if not ready else "cordoned" if cordoned else "tainted"
        out.append(NodeLoad(name=name, up=up, cpus=cpus, free_cpus=max(0.0, cpus - used.get(name, 0.0)) if up else 0,
                            state=state))
    return Capacity(nodes=out, pending_jobs=pending,
                    note="pods of other namespaces are not counted")


def _conditions(job: dict) -> dict[str, dict]:
    return {c["type"]: c for c in job.get("status", {}).get("conditions", []) if c.get("status") == "True"}


def nodes_status(job_id: str, job: dict, pods: list[dict]) -> JobStatus:
    """A job over several nodes, from its pods: one per node, the first runs the commands."""
    def index(p: dict) -> int:
        return int(p["metadata"].get("annotations", {}).get(INDEX_ANNOTATION, 0))

    pods = sorted(pods, key=index)
    sts = [pod_status(job_id, p) for p in pods]
    nodes = ",".join(dict.fromkeys(st.nodes for st in sts if st.nodes)) or None
    over = _conditions(job)
    if "Complete" in over or (pods and index(pods[0]) == 0 and sts[0].state == JobState.COMPLETED):
        return JobStatus(job_id=job_id, state=JobState.COMPLETED, raw_state="Complete", exit_code=0, nodes=nodes)
    # the failure that ended the job, not the pods that Kubernetes stopped because of it
    failed = [(bool(p["metadata"].get("deletionTimestamp")), index(p), st) for p, st in zip(pods, sts, strict=True)
              if st.state == JobState.FAILED]
    if failed:
        _, i, st = min(failed, key=lambda f: f[:2])
        st.raw_state = f"{st.raw_state} (pod {i} on {st.nodes})"
        st.nodes = nodes
        return st
    if "Failed" in over or "FailureTarget" in over:
        return job_status(job_id, job, None)
    want = job["spec"]["parallelism"]
    up = sum(st.state == JobState.RUNNING for st in sts)
    if up == want:
        return JobStatus(job_id=job_id, state=JobState.RUNNING, raw_state="Running", nodes=nodes)
    held = [st for st in sts if st.state != JobState.RUNNING]
    first = next((st for st in held if st.state == JobState.PENDING), held[0] if held else None)
    if first is None:
        # no pod yet; or one is gone and the Job does not say so yet: the next poll knows
        return JobStatus(job_id=job_id, state=JobState.UNKNOWN if up else JobState.PENDING, raw_state="Pending")
    first.detail = f"{up} of {want} nodes ready" + (f"; {first.detail}" if first.detail else "")
    first.nodes = nodes
    return first


def job_status(job_id: str, job: dict, index: int | None) -> JobStatus:
    """From the Job alone: no pod yet, or its pod is gone."""
    conds = _conditions(job)
    if index is not None:
        s = job.get("status", {})
        for key, state in (("completedIndexes", JobState.COMPLETED), ("failedIndexes", JobState.FAILED)):
            if index in expand_indexes(s.get(key, "")):
                return JobStatus(job_id=job_id, state=state, raw_state=state.value.title())
    elif "Complete" in conds:
        return JobStatus(job_id=job_id, state=JobState.COMPLETED, raw_state="Complete", exit_code=0)
    if "Failed" in conds:
        # the pod was deleted with its node or evicted
        return JobStatus(job_id=job_id, state=JobState.FAILED, reason="node_fail",
                         raw_state=conds["Failed"].get("reason") or "Failed")
    return JobStatus(job_id=job_id, state=JobState.PENDING, raw_state="Pending")


def expand_indexes(text: str) -> set[int]:
    """ "0,2-4" -> {0, 2, 3, 4}"""
    out: set[int] = set()
    for part in filter(None, text.split(",")):
        a, _, b = part.partition("-")
        out |= set(range(int(a), int(b or a) + 1))
    return out


def pod_status(job_id: str, pod: dict) -> JobStatus:
    s = pod.get("status", {})
    phase = s.get("phase", "Pending")
    conds = {c["type"]: c for c in s.get("conditions", [])}
    cs = next(iter(s.get("containerStatuses", [])), {}).get("state", {})
    ended = cs.get("terminated") or {}
    node = pod.get("spec", {}).get("nodeName")

    def out(state: JobState, raw: str, reason: str | None = None, detail: str | None = None) -> JobStatus:
        return JobStatus(job_id=job_id, state=state, raw_state=raw, nodes=node, reason=reason, detail=detail,
                         exit_code=ended.get("exitCode"))
    if phase == "Succeeded":
        return out(JobState.COMPLETED, "Succeeded")
    if phase == "Failed":
        raw = s.get("reason") or ended.get("reason") or "Failed"
        said = (ended.get("message") or "").strip()  # by the script of a job over several nodes
        if said in ("walltime", "nodes"):
            return out(JobState.FAILED, {"walltime": "DeadlineExceeded", "nodes": "NodesMissing"}[said], said)
        if raw == "DeadlineExceeded":
            return out(JobState.FAILED, raw, "walltime")
        if raw == "OOMKilled" or ended.get("reason") == "OOMKilled":
            return out(JobState.FAILED, "OOMKilled", "memory")
        if conds.get("DisruptionTarget", {}).get("status") == "True" or raw in ("NodeLost", "NodeShutdown", "Evicted",
                                                                                "Terminated"):
            why = conds.get("DisruptionTarget", {}).get("reason")
            return out(JobState.FAILED, why or raw, "preempted" if why == "PreemptionByScheduler" else "node_fail")
        return out(JobState.FAILED, raw)
    if phase == "Running":
        return out(JobState.RUNNING, "Running")
    if conds.get("PodScheduled", {}).get("status") != "True":
        c = conds.get("PodScheduled", {})
        return out(JobState.PENDING, c.get("reason") or "Pending", detail=(c.get("message") or "").split(" preemption:")[0][:300] or None)
    wait = cs.get("waiting") or {}
    why = wait.get("reason") or "ContainerCreating"
    if why in _START_TROUBLE:
        return out(JobState.CONFIGURING, why, detail=f"{why}: {wait.get('message') or ''}"[:300].rstrip(": "))
    return out(JobState.CONFIGURING, why)
