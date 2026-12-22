import hashlib
import json
from typing import ClassVar

import httpx
import pytest
import simkivo_cloud.azure as azmod
from simkivo_cloud import CloudError
from simkivo_cloud.azure import AzureCycleCloud
from simkivo_scheduler.transport import CommandResult

INSTALLER = b"print('cyclecloud install')\n"


class FakeAz:
    def __init__(self):
        self.calls = []
        self.used: dict[str, int] = {}  # family -> vCPUs already in use
        self.default_sub = "00000000-0000-0000-0000-000000000000"
        self.groups: set[str] = set()
        self.power = "running"
        self.disks: list[dict] = []

    async def __call__(self, *args, parse=True, timeout=1800):
        self.calls.append(args)
        a = " ".join(args)
        if a.startswith("account show"):
            sub = args[args.index("--subscription") + 1] if "--subscription" in args else self.default_sub
            return {"id": sub, "name": f"Sub {sub[:4]}", "state": "Enabled",
                    "user": {"name": "someone@example.com"}}
        if a.startswith("account list"):
            return [{"id": self.default_sub, "name": "Sub 0000", "isDefault": True, "state": "Enabled"},
                    {"id": "11111111-1111-1111-1111-111111111111", "name": "Sub 1111",
                     "isDefault": False, "state": "Enabled"}]
        if a.startswith("disk list"):  # a list, or a function for disks that change over time
            return self.disks() if callable(self.disks) else self.disks
        if a.startswith("vm get-instance-view"):
            return ["ProvisioningState/succeeded", f"PowerState/{self.power}"]
        if a.startswith("group exists"):
            return "true" if args[args.index("-n") + 1] in self.groups else "false"
        if a.startswith("vm image terms show"):
            return {"accepted": False}
        if a.startswith("deployment group create"):
            return {"properties": {"outputs": {k: {"value": v} for k, v in {
                "publicIp": "198.51.100.7", "privateIp": "10.40.0.4", "principalId": "pid-1",
                "vmName": "lab-cyclecloud", "computeSubnetId": "/subnets/compute",
                "storageName": "skvlababc123"}.items()}}}
        if a.startswith("vm list-skus"):
            def sku(name, family, vcpus, ctrl, restricted=False):
                return {"name": name, "family": family,
                        "restrictions": [{"reasonCode": "NotAvailableForSubscription"}] if restricted else [],
                        "capabilities": [{"name": "vCPUs", "value": str(vcpus)},
                                         {"name": "DiskControllerTypes", "value": ctrl}]}
            return [sku("Standard_D2as_v7", "StandardDasv7Family", 2, "NVMe"),
                    sku("Standard_D4as_v7", "StandardDasv7Family", 4, "NVMe"),
                    sku("Standard_F4as_v7", "StandardFasv7Family", 4, "NVMe"),
                    sku("Standard_F4s_v2", "standardFSv2Family", 4, "SCSI"),
                    sku("Standard_D4s_v3", "standardDSv3Family", 4, "SCSI, NVMe"),
                    sku("Standard_D2s_v3", "standardDSv3Family", 2, "SCSI, NVMe"),
                    sku("Standard_HB176rs_v4", "standardHBv4Family", 176, "SCSI", restricted=True)]
        if a.startswith("vm list-usage"):
            return [{"name": {"value": f}, "currentValue": self.used.get(f, 0), "limit": n} for f, n in (
                ("StandardDasv7Family", 10), ("StandardFasv7Family", 10),
                ("standardFSv2Family", 10), ("standardDSv3Family", 10), ("lowPriorityCores", 128))]
        if a.startswith("vm create"):
            return {"privateIpAddress": "10.40.1.9", "id": "/vm/imgbuild"}
        if a.startswith("vm show"):
            return {"id": "/subscriptions/x/resourceGroups/simkivo-lab-rg/providers/Microsoft.Compute/virtualMachines/lab-imgbuild"}
        if a.startswith("sig image-version create"):
            v = args[args.index("--gallery-image-version") + 1]
            return {"id": f"/galleries/simkivo_lab/images/ubuntu22-simkivo/versions/{v}"}
        return {} if parse else ""


class FakeSSH:
    """Answers the CycleCloud VM's commands; records commands and stdin."""

    sessions: ClassVar[list] = []

    existing: ClassVar[list] = []  # clusters already defined on the CycleCloud server

    def __init__(self, **kw):
        self.kw, self.commands, self.inputs, self.files = kw, [], [], {}
        FakeSSH.sessions.append(self)

    async def run(self, cmd, check=True, input=None):
        self.commands.append(cmd)
        self.inputs.append(input)
        out = ""
        if "Cloud.Locker" in cmd:
            out = json.dumps([{"State": "Created"}])
        elif "SELECT ClusterName, IsTemplate" in cmd:
            out = json.dumps(self.existing)
        elif "IsTemplate" in cmd:
            out = json.dumps([{"ClusterName": "slurm_template_3.0.12"},
                              {"ClusterName": "openpbs_template_2.1.0"}])
        elif "show_nodes" in cmd:  # as CycleCloud 8.11 prints it
            out = json.dumps([{"Name": "scheduler", "ClusterName": "lab-slurm", "State": "Started",
                               "TargetState": "Started", "Credentials": "azure",
                               "Instance": {"PrivateIp": "10.40.1.5", "MachineType": "Standard_D4as_v7"}}])
        elif "ssh-keyscan" in cmd:
            out = "10.40.1.5 ssh-ed25519 AAAAC3Nza\n"
        return CommandResult(0, out, "")

    async def write_text(self, path, content, mode=0o644):
        self.files[path] = content

    async def close(self):
        pass


def http_client():
    def handler(request):
        if request.url.host == "api.ipify.org":
            return httpx.Response(200, text="203.0.113.9")
        if request.url.host == "raw.githubusercontent.com":
            return httpx.Response(200, content=INSTALLER)
        if request.url.host == "prices.azure.com":
            return httpx.Response(200, json={"Items": [
                {"productName": "Virtual Machines FSv2 Series", "skuName": "F4s v2", "retailPrice": 0.2},
                {"productName": "Virtual Machines FSv2 Series Windows", "skuName": "F4s v2", "retailPrice": 0.4},
                {"productName": "Virtual Machines FSv2 Series", "skuName": "F4s v2 Spot", "retailPrice": 0.04}]})
        return httpx.Response(404)
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.fixture(autouse=True)
def fresh_sku_cache(monkeypatch):
    monkeypatch.setattr(azmod, "_SKUS", {})


async def test_sku_list_is_fetched_once_and_cached(prov, tmp_path):
    p, az = prov
    fam = await p._families("japaneast", {"Standard_F4s_v2", "Standard_HB176rs_v4"})
    assert fam == {"Standard_F4s_v2": ("standardFSv2Family", 4)}  # restricted sizes left out
    await p._families("japaneast", {"Standard_D4s_v3"})
    assert sum(1 for c in az.calls if c[:2] == ("vm", "list-skus")) == 1
    assert list((tmp_path / "_cache").glob("skus-v2-*-japaneast.json"))


@pytest.fixture
def prov(tmp_path, monkeypatch):
    monkeypatch.setattr(azmod, "CC_INSTALL_SHA256", hashlib.sha256(INSTALLER).hexdigest())
    FakeSSH.sessions = []
    az = FakeAz()
    p = AzureCycleCloud(tmp_path, az=az, connect=FakeSSH, http=http_client())

    async def trust(host, known_hosts, tries=40):
        known_hosts.write_text(f"{host} ssh-ed25519 AAAA\n")
    monkeypatch.setattr(p, "_trust_host", trust)
    return p, az


async def collect(steps, step, state, detail):
    steps.append((step, state))


async def test_create_server_keeps_the_password_off_command_lines(prov, tmp_path):
    p, az = prov
    steps = []
    rec = await p.create_server("lab", {}, lambda *a: collect(steps, *a))
    assert rec["public_ip"] == "198.51.100.7" and rec["allowed_ip"] == "203.0.113.9"
    assert rec["resource_group"] == "simkivo-lab-rg" and rec["state"] == "ready"
    assert rec["subscription_id"] == az.default_sub and rec["subscription_name"] == "Sub 0000"
    password = json.loads((tmp_path / "lab" / "secrets.json").read_text())["admin_password"]
    assert (tmp_path / "lab" / "secrets.json").stat().st_mode & 0o777 == 0o600
    assert (tmp_path / "lab" / "id_rsa").stat().st_mode & 0o777 == 0o600
    assert "BEGIN RSA PRIVATE KEY" in (tmp_path / "lab" / "id_rsa").read_text()  # PEM for the CLI
    # Azure: group, terms accepted (they were not), Bicep with the user's IP, three roles
    joined = [" ".join(c) for c in az.calls]
    dep = next(c for c in joined if c.startswith("deployment group create"))
    assert "allowedSourceIp=203.0.113.9" in dep and "sshPublicKey=ssh-rsa " in dep
    # auto size: the newest AMD D2, which only has NVMe disks
    assert "vmSize=Standard_D2as_v7" in dep and "diskControllerType=NVMe" in dep
    # plain Ubuntu with a 128 GB OS disk and no data disk; no Marketplace terms needed then
    assert "image=ubuntu" in dep and "osDiskSizeGB=128" in dep
    assert not any(c.startswith("vm image terms") for c in joined)
    # every call names the subscription explicitly (not the CLI default of the moment)
    for c in az.calls:
        if c[0] != "ad" and c[:2] != ("account", "list") and c[:2] != ("account", "show"):
            assert c[-2:] == ("--subscription", az.default_sub), c
    group = next(c for c in joined if c.startswith("group create"))
    assert "-n simkivo-lab-rg" in group and "managed-by=simkivo" in group and "simkivo-server=lab" in group
    roles = [c for c in joined if c.startswith("role assignment create")]
    assert len(roles) == 3 and all("/subscriptions/00000000" in r for r in roles)
    # the password only travels on stdin
    assert not any(password in c for c in joined)
    cc = FakeSSH.sessions[0]
    assert not any(password in c for c in cc.commands)
    assert cc.inputs.count(password) == 2  # install + cyclecloud initialize
    assert any(i and "repos/cyclecloud stable main" in i for i in cc.inputs)  # CycleCloud package
    assert "sudo bash -s" in cc.commands
    install = next(c for c in cc.commands if "simkivo_cc_install.py" in c and "sudo" in c)
    assert "--useManagedIdentity" in install and "--storageAccount=skvlababc123" in install
    assert "--resourceGroup=simkivo-lab-rg" in install  # cluster nodes land in the same group
    assert cc.files["/tmp/simkivo_cc_install.py"] == INSTALLER.decode()
    assert [s for s, st in steps if st == "done"] == [
        "secrets", "group", "deploy", "roles", "ssh", "install", "cli", "locker"]


async def test_installer_hash_is_checked(prov, monkeypatch):
    p, _ = prov
    monkeypatch.setattr(azmod, "CC_INSTALL_SHA256", "0" * 64)
    with pytest.raises(CloudError, match="SHA-256"):
        await p._fetch_installer()


async def test_create_cluster_registers_ssh_through_the_cyclecloud_vm(prov, tmp_path):
    p, _ = prov
    server = {"name": "lab", "region": "japaneast", "admin_user": "cycleadmin",
              "public_ip": "198.51.100.7", "compute_subnet_id": "/subnets/compute",
              "url": "https://198.51.100.7/"}
    (tmp_path / "lab").mkdir()
    (tmp_path / "lab" / "known_hosts").write_text("198.51.100.7 ssh-ed25519 AAAA\n")
    out = await p.create_cluster(server, "lab-slurm", {"scheduler": "slurm"},  # Spot by default
                                 lambda *a: collect([], *a))
    cc = FakeSSH.sessions[0]
    create = next(c for c in cc.commands if "create_cluster" in c)
    assert "slurm_template_3.0.12" in create and "lab-slurm" in create
    params = json.loads(next(v for k, v in cc.files.items() if k.endswith("_params.json")))
    # Spot lives in the htc partition of the Slurm 4 template; jobs are sent there
    assert params["SubnetId"] == "/subnets/compute" and params["HTCUseLowPrio"] is True
    assert params["HTCMachineType"] == "Standard_F4as_v7" and params["MaxHTCExecuteNodeCount"] == 2
    assert params["MaxHPCExecuteNodeCount"] == 0 and "HPCUseLowPrio" not in params
    assert params["SchedulerMachineType"] == "Standard_D4as_v7"
    # OpenFOAM comes with the simkivo cluster-init project, uploaded to the locker first
    init = params["HTCClusterInitSpecs"]["simkivo:default:1.0.5"]
    assert init["Project"] == "simkivo" and init["Locker"] == "azure-storage"
    assert params["SchedulerClusterInitSpecs"] == params["HTCClusterInitSpecs"]
    upload = next(i for i, c in enumerate(cc.commands) if "project upload azure-storage" in c)
    assert upload < next(i for i, c in enumerate(cc.commands) if "create_cluster" in c)
    script = next(v for k, v in cc.files.items() if k.endswith("10-openfoam.sh"))
    assert "openfoam2606-default" in script and "signed-by=" in script
    assert "openmpi-bin libopenmpi-dev" in script  # the HPC images only pretend to have them
    assert sum(k.endswith("specs/base/cluster-init/scripts/05-python.sh") for k in cc.files) == 1
    assert "get-pip.py" in next(v for k, v in cc.files.items() if k.endswith("05-python.sh"))
    assert init["Order"] < 10000  # before the Slurm project, which needs that pip
    assert out["config"]["defaults"] == {"queue": "htc"} and "modules" not in out["config"]
    assert out["config"]["array_max_parallel"] == 2  # max_compute_nodes
    assert out["config"]["env"]["SIMKIVO_MPIRUN_FLAGS"] == (
        "--mca btl_tcp_if_include 10.40.1.0/24 --mca oob_tcp_if_include 10.40.1.0/24")
    cfg = out["config"]
    assert cfg["transport"]["host"] == "10.40.1.5"
    assert cfg["transport"]["jump_host"] == "cycleadmin@198.51.100.7:22"
    assert cfg["cyclecloud"]["ssh"]["host"] == "198.51.100.7" and cfg["provider"] == "cyclecloud"
    assert cfg["max_tasks_per_node"] == 4 and cfg["price_per_core_hour"] == 0.01  # spot 0.04 / 4
    assert out["cloud"] == {"kind": "azure-cyclecloud", "server": "lab", "cluster_name": "lab-slurm",
                            "template": "slurm_template_3.0.12", "spec": out["cloud"]["spec"]}
    assert "10.40.1.5" in (tmp_path / "lab" / "known_hosts").read_text()
    # the registry accepts it as is (keys inside the data directory's cloud/ folder)
    from simkivo_scheduler.config import ClusterConfig
    ClusterConfig.model_validate(cfg)


async def test_pbs_template_and_plans(prov):
    p, _ = prov

    class T(FakeSSH):
        pass
    assert await p._template(T(), "pbs") == "openpbs_template_2.1.0"
    srv = {"name": "lab", "region": "japaneast"}
    plan = await p.plan("cluster", {"spot": False}, srv)
    assert plan.items[1].sku == "Standard_F4as_v7" and "AMD, first choice" in plan.items[1].note
    assert plan.items[1].unit_price == 0.2  # Linux pay-as-you-go, not Windows or Spot
    spot = await p.plan("cluster", {}, srv)
    assert spot.items[1].sku == "Standard_F4as_v7 Spot" and spot.items[1].unit_price == 0.04
    # an entered size is used as is, and the quota check still warns
    big = await p.plan("cluster", {"spot": False, "compute_vm_size": "Standard_F4s_v2",
                                   "max_compute_nodes": 3}, srv)
    assert big.items[1].note.endswith("as entered") and any("Quota" in w for w in big.warnings)
    # nothing fits: 3 x 4 vCPU exceeds every 10-vCPU family
    with pytest.raises(CloudError, match="no compute VM size fits"):
        await p.plan("cluster", {"spot": False, "max_compute_nodes": 3}, srv)


async def test_falls_back_to_intel_when_amd_quota_is_used_up(prov):
    p, az = prov
    az.used["StandardDasv7Family"] = 9  # 1 vCPU left: no D2as_v7
    size, why = await p.pick_size("japaneast", "server", "auto")
    assert size == "Standard_D2s_v3" and why.startswith("Intel; skipped Standard_D2as_v7: "
                                                        "StandardDasv7Family quota 1 < 2")
    assert await p.controller("japaneast", size) == "SCSI"  # SCSI and NVMe: default controller
    assert await p.controller("japaneast", "Standard_D2as_v7") == "NVMe"


async def test_subscription_is_chosen_checked_and_kept(prov):
    p, az = prov
    other = "11111111-1111-1111-1111-111111111111"
    assert [a["name"] for a in await p.accounts()] == ["Sub 0000", "Sub 1111"]
    az.groups.add("simkivo-lab-rg")
    checks = {c.name: c for c in await p.preflight({"subscription_id": other}, "lab")}
    assert checks["Azure subscription"].ok and other in checks["Azure subscription"].detail
    assert not checks["Resource group simkivo-lab-rg"].ok  # exists: never mixed with others
    assert checks["Resource group simkivo-lab-rg"].fix.startswith("choose another name")
    with pytest.raises(CloudError, match="already exists"):
        await p.create_server("lab", {"subscription_id": other}, lambda *a: collect([], *a))
    plan = await p.plan("server", {"subscription_id": other, "resource_group": "team-hpc-rg"}, name="lab")
    assert "team-hpc-rg" in plan.summary and other in plan.summary

    # deleting uses the subscription the server was created in, whatever the CLI default is now
    az.calls.clear()
    az.default_sub = "22222222-2222-2222-2222-222222222222"
    await p.delete_server({"name": "lab", "subscription_id": other, "resource_group": "simkivo-lab-rg",
                           "principal_id": "pid-1"}, lambda *a: collect([], *a))
    deletes = [c for c in az.calls if c[:2] in (("group", "delete"), ("role", "assignment"))]
    assert deletes and all(c[-2:] == ("--subscription", other) for c in deletes)
    assert any(f"/subscriptions/{other}" in " ".join(c) for c in deletes)


def test_template_parameters_per_scheduler(prov):
    p, _ = prov
    from simkivo_cloud.azure import ClusterSpec
    srv = {"region": "japaneast", "compute_subnet_id": "/s"}
    regular = p._cluster_params(srv, ClusterSpec(spot=False, scheduler_vm_size="A", compute_vm_size="B"), 4)
    assert regular["HPCMachineType"] == "B" and regular["MaxHTCExecuteNodeCount"] == 0
    assert p.partition(ClusterSpec(spot=False)) == "hpc"
    pbs = p._cluster_params(srv, ClusterSpec(scheduler="pbs", max_compute_nodes=3,
                                             scheduler_vm_size="A", compute_vm_size="B"), 4)
    assert (pbs["serverMachineType"], pbs["ExecuteMachineType"], pbs["MaxExecuteCoreCount"],
            pbs["UseLowPrio"]) == ("A", "B", 12, True)
    assert "ImageName" in pbs and p.partition(ClusterSpec(scheduler="pbs")) is None


async def test_retry_keeps_an_already_defined_cluster(prov, tmp_path):
    p, _ = prov
    server = {"name": "lab", "region": "japaneast", "admin_user": "cycleadmin",
              "public_ip": "198.51.100.7", "compute_subnet_id": "/subnets/compute", "url": "u"}
    (tmp_path / "lab").mkdir()
    (tmp_path / "lab" / "known_hosts").write_text("")
    FakeSSH.existing = [{"ClusterName": "lab-slurm"}]
    try:
        out = await p.create_cluster(server, "lab-slurm", {}, lambda *a: collect([], *a))
    finally:
        FakeSSH.existing = []
    assert not any("create_cluster" in c for c in FakeSSH.sessions[0].commands)
    assert out["config"]["transport"]["host"] == "10.40.1.5"


async def test_keys_are_new_for_every_server_and_removed_with_it(prov, tmp_path):
    p, az = prov
    await p.create_server("lab", {}, lambda *a: collect([], *a))
    first = (tmp_path / "lab" / "id_rsa.pub").read_text()
    pw1 = json.loads((tmp_path / "lab" / "secrets.json").read_text())["admin_password"]
    await p.delete_server({"name": "lab", "resource_group": "simkivo-lab-rg", "principal_id": "p",
                           "subscription_id": az.default_sub}, lambda *a: collect([], *a))
    assert not (tmp_path / "lab").exists()  # key and password went with the server
    (tmp_path / "lab").mkdir()
    (tmp_path / "lab" / "id_rsa").write_text("stale key from an older server")
    await p.create_server("lab", {}, lambda *a: collect([], *a))
    assert (tmp_path / "lab" / "id_rsa.pub").read_text() != first
    assert "stale" not in (tmp_path / "lab" / "id_rsa").read_text()
    assert json.loads((tmp_path / "lab" / "secrets.json").read_text())["admin_password"] != pw1


async def test_marketplace_image_is_still_available(prov):
    p, az = prov
    await p.create_server("mk", {"image": "marketplace"}, lambda *a: collect([], *a))
    joined = [" ".join(c) for c in az.calls]
    assert any(c.startswith("vm image terms accept") for c in joined)
    assert "image=marketplace" in next(c for c in joined if c.startswith("deployment group create"))
    assert "sudo bash -s" not in FakeSSH.sessions[-1].commands  # CycleCloud is preinstalled there


SERVER = {"name": "lab", "region": "japaneast", "admin_user": "cycleadmin", "public_ip": "198.51.100.7",
          "compute_subnet_id": "/subnets/compute", "url": "u", "resource_group": "simkivo-lab-rg",
          "vm_name": "lab-cyclecloud", "subscription_id": "00000000-0000-0000-0000-000000000000"}


async def test_a_stopped_cyclecloud_vm_gives_a_clear_message(prov, tmp_path):
    p, az = prov
    az.power = "deallocated"
    with pytest.raises(CloudError, match="lab-cyclecloud is stopped \\(deallocated\\). Start the server"):
        await p.create_cluster(SERVER, "lab-pbs", {"scheduler": "pbs"}, lambda *a: collect([], *a))
    assert FakeSSH.sessions == []  # no SSH attempt (it would only time out)
    assert await p.server_power(SERVER) == "deallocated"


async def test_rhel_compatible_node_os(prov, tmp_path):
    p, az = prov
    from simkivo_cloud.azure import ClusterSpec, node_image
    assert node_image(ClusterSpec(os="alma9-hpc")) == ("almalinux:almalinux-hpc:9-hpc-gen2:latest", True)
    assert node_image(ClusterSpec(os="rocky9"))[0].startswith("resf:rockylinux-x86_64:9-base")
    with pytest.raises(CloudError, match="custom node OS"):
        node_image(ClusterSpec(os="custom"))
    plan = await p.plan("cluster", {"os": "alma8-hpc"}, SERVER)
    assert any("Marketplace terms" in w for w in plan.warnings)
    (tmp_path / "lab").mkdir()
    (tmp_path / "lab" / "known_hosts").write_text("")
    out = await p.create_cluster(SERVER, "lab-alma", {"os": "alma8-hpc"}, lambda *a: collect([], *a))
    assert any(c[:4] == ("vm", "image", "terms", "accept") and "almalinux:almalinux-hpc:8_10-hpc-gen2:latest" in c
               for c in az.calls)
    params = json.loads(next(v for k, v in FakeSSH.sessions[0].files.items() if k.endswith("_params.json")))
    assert params["SchedulerImageName"] == params["HTCImageName"] == "almalinux:almalinux-hpc:8_10-hpc-gen2:latest"
    assert out["config"]["scheduler"] == "slurm"


def test_openpbs_needs_a_rhel_compatible_os():
    from simkivo_cloud.azure import ClusterSpec, node_image, node_os
    assert node_os(ClusterSpec(scheduler="pbs")) == "alma8-hpc"
    assert node_os(ClusterSpec()) == "ubuntu22"  # plain Ubuntu: OpenFOAM installs cleanly
    assert node_image(ClusterSpec(scheduler="pbs", os="rocky9"))[0].startswith("resf:")
    with pytest.raises(CloudError, match="yum"):
        node_image(ClusterSpec(scheduler="pbs", os="ubuntu22-hpc"))


async def test_reused_ip_gets_its_new_host_key(prov, tmp_path):
    p, _ = prov
    kh = tmp_path / "kh"
    kh.write_text("198.51.100.7 ssh-ed25519 CCVM\n10.40.1.5 ssh-ed25519 OLDNODE\n")
    await p._trust_node(SERVER, "10.40.1.5", kh)
    lines = kh.read_text().splitlines()
    assert "10.40.1.5 ssh-ed25519 OLDNODE" not in lines and "10.40.1.5 ssh-ed25519 AAAAC3Nza" in lines
    assert "198.51.100.7 ssh-ed25519 CCVM" in lines


async def test_small_sched_and_shared_disks():
    from simkivo_cloud.azure import AzureCycleCloud, ClusterSpec
    srv = {"region": "japaneast", "compute_subnet_id": "/s"}
    for sched in ("slurm", "pbs"):
        params = AzureCycleCloud._cluster_params(None, srv, ClusterSpec(scheduler=sched, scheduler_vm_size="A",
                                                                        compute_vm_size="B"), 4)
        assert (params["SchedFilesystemSize"], params["FilesystemSize"]) == (64, 128)
        assert params["UseBuiltinSched"] is True


async def test_disks_still_detaching_are_waited_for(prov, monkeypatch):
    p, az = prov

    async def no_wait(_s):
        pass
    monkeypatch.setattr(azmod.asyncio, "sleep", no_wait)
    polls = []

    def listing():  # detached by the second look
        polls.append(1)
        return [{"name": "scheduler-X-sched", "tags": {"ClusterName": "lab-slurm"}, "diskSizeGB": 64,
                 "diskState": "Attached" if len(polls) < 2 else "Unattached"}]
    az.disks = listing
    steps = []

    async def prog(step, state, detail):
        steps.append((step, state, detail))
    await p.delete_cluster(SERVER, {"cluster_name": "lab-slurm"}, prog)
    assert [c[c.index("-n") + 1] for c in az.calls if c[:2] == ("disk", "delete")] == ["scheduler-X-sched"]
    assert ("disks", "running", "waiting for the disks to detach") in steps


async def test_deleting_a_cluster_removes_the_disks_it_left(prov, monkeypatch):
    """CycleCloud keeps persistent disks: they are deleted from Azure, saying why."""
    p, az = prov

    async def no_wait(_s):
        pass
    monkeypatch.setattr(azmod.asyncio, "sleep", no_wait)
    tag = {"ClusterName": "lab-slurm"}
    az.disks = [
        {"name": "scheduler-X-sched", "tags": tag, "diskState": "Unattached", "diskSizeGB": 64},
        {"name": "scheduler-X-shared", "tags": {"CycleCloudCluster": "/sites/s/clusters/lab-slurm"},
         "diskState": "Unattached", "diskSizeGB": 128},
        {"name": "other-cluster-sched", "tags": {"ClusterName": "lab-pbs"}, "diskState": "Unattached"},
        {"name": "lab-cyclecloud_OsDisk", "tags": {"managed-by": "simkivo"}, "diskState": "Attached"},
    ]
    steps = []

    async def prog(step, state, detail):
        steps.append((step, state, detail))
    await p.delete_cluster(SERVER, {"cluster_name": "lab-slurm"}, prog)
    deleted = [c[c.index("-n") + 1] for c in az.calls if c[:2] == ("disk", "delete")]
    assert deleted == ["scheduler-X-sched", "scheduler-X-shared"]  # only this cluster's disks
    assert ("disks", "done", "CycleCloud does not delete persistent disks: deleted 2 (192 GB) from Azure") in steps

    az.calls.clear()
    az.disks[0]["diskState"] = "Attached"
    with pytest.raises(CloudError, match="still attached: scheduler-X-sched.*nothing was deleted"):
        await p.delete_cluster(SERVER, {"cluster_name": "lab-slurm"}, prog)
    assert not any(c[:2] == ("disk", "delete") for c in az.calls)


def test_openfoam_cluster_init_is_optional(prov):
    from simkivo_cloud.azure import ClusterSpec
    p, _ = prov
    srv = {"region": "japaneast", "compute_subnet_id": "/s"}
    off = p._cluster_params(srv, ClusterSpec(install_openfoam=False, scheduler_vm_size="A",
                                             compute_vm_size="B"), 4)
    # without OpenFOAM the nodes still need pip for Python 3.11, or Slurm's own setup fails
    assert set(off["SchedulerClusterInitSpecs"]) == set(off["HTCClusterInitSpecs"]) == {"simkivo:base:1.0.5"}
    assert set(azmod.PROJECT_SPECS["base"]) == {"05-python.sh", "06-acl.sh", "07-openmpi.sh"}
    pbs = p._cluster_params(srv, ClusterSpec(scheduler="pbs", scheduler_vm_size="A",
                                             compute_vm_size="B"), 4)
    assert set(pbs["ExecuteClusterInitSpecs"]) == {"simkivo:default:1.0.5"}
    assert pbs["serverClusterInitSpecs"] == pbs["ExecuteClusterInitSpecs"]


def test_openfoam_stays_off_the_hpc_images():
    from simkivo_cloud.azure import OPENFOAM_INIT, ClusterSpec, node_image
    assert node_image(ClusterSpec())[0].startswith("Canonical:")
    # on the HPC images the OS Open MPI would replace the InfiniBand stack
    # (CycleCloud's health agent creates /opt/azurehpc on plain images too: HPC-X tells them apart)
    assert "/opt/hpcx-*" in OPENFOAM_INIT and OPENFOAM_INIT.index("hpcx") < OPENFOAM_INIT.index("apt-get")


async def test_a_node_setup_failing_over_and_over_is_reported(prov, tmp_path, monkeypatch):
    """CycleCloud keeps saying "Awaiting software installation" while jetpack retries a failed
    cluster-init: the node's own log names the failure, and it ends the wait after 10 minutes."""
    p, _ = prov

    async def no_wait(_s):
        pass
    monkeypatch.setattr(azmod.asyncio, "sleep", no_wait)

    class Stuck(FakeSSH):
        async def run(self, cmd, check=True, input=None):
            if "show_nodes" in cmd:
                self.commands.append(cmd)
                return CommandResult(0, json.dumps([{"Name": "scheduler", "State": "Installation",
                                                     "Instance": {"PrivateIp": "10.40.1.4"}}]), "")
            if "jetpack.log" in cmd:
                self.commands.append(cmd)
                return CommandResult(0, "2026-12-04 06:41:50 ERROR    cluster-init stage 'configure' for "
                                        "project 'slurm' failed with exit code 1 (2.2 sec)\n"
                                        "2026-12-04 06:41:50 ERROR    Converge failed: Summary: x\n", "")
            return await super().run(cmd, check, input)
    p._connect = Stuck
    (tmp_path / "lab").mkdir(exist_ok=True)
    details = []

    async def progress(step, state, detail):
        details.append(detail)
    with pytest.raises(CloudError, match="keeps failing: cluster-init stage 'configure' for project 'slurm'"):
        await p.create_cluster(SERVER, "lab-slurm", {}, progress)
    assert any(d.startswith("node setup retrying: cluster-init stage") for d in details)
    node = [s for s in FakeSSH.sessions if s.kw.get("host") == "10.40.1.4"]
    assert node and node[0].kw["jump_host"] == "cycleadmin@" + SERVER["public_ip"] + ":22"


async def test_node_image_is_built_in_a_gallery_and_used_by_new_clusters(prov, tmp_path):
    p, az = prov
    (tmp_path / "lab").mkdir(exist_ok=True)
    (tmp_path / "lab" / "id_rsa.pub").write_text("ssh-rsa AAAA simkivo-lab\n")
    srv = {**SERVER, "compute_subnet_id": "/subnets/compute"}
    out = await p.build_image(srv, lambda *a: collect([], *a))
    assert out["node_image"].startswith("/galleries/simkivo_lab/images/ubuntu22-simkivo/versions/1.")
    calls = [" ".join(c) for c in az.calls]
    create = next(c for c in calls if c.startswith("vm create"))
    assert "--public-ip-address  " in create and "Canonical:0001-com-ubuntu-server-jammy" in create
    assert "--subnet /subnets/compute" in create and "--os-disk-delete-option Delete" in create
    order = [next(i for i, c in enumerate(calls) if c.startswith(k)) for k in (
        "vm create", "vm deallocate", "vm generalize", "sig image-version create", "vm delete")]
    assert order == sorted(order)  # built, captured, then the build VM goes
    node = next(s for s in FakeSSH.sessions if s.kw.get("host") == "10.40.1.9")
    assert node.inputs[:4] == [azmod.PYTHON_INIT, azmod.ACL_INIT, azmod.MPI_INIT, azmod.OPENFOAM_INIT]
    assert any("waagent -deprovision+user" in c for c in node.commands)

    from simkivo_cloud.azure import ClusterSpec, cluster_image
    srv = {**srv, **out}
    assert cluster_image(srv, ClusterSpec()) == out["node_image"]
    assert cluster_image(srv, ClusterSpec(prebuilt_image=False)).startswith("Canonical:")
    assert cluster_image(srv, ClusterSpec(scheduler="pbs")).startswith("almalinux:")
    plan = await p.plan("cluster", {}, server=srv)
    assert any("node image" in s for s in plan.steps)


async def test_node_problems_name_the_failing_node(prov, monkeypatch):
    p, _ = prov

    class Nodes(FakeSSH):
        async def run(self, cmd, check=True, input=None):
            if "show_nodes" in cmd:
                return CommandResult(0, json.dumps([
                    {"Name": "scheduler", "State": "Started", "Instance": {"PrivateIp": "10.40.1.4"}},
                    {"Name": "lab-htc-1", "State": "Installation", "Instance": {"PrivateIp": "10.40.1.6"}},
                    {"Name": "lab-htc-2", "State": "Failed", "StatusMessage": "Spot capacity"}]), "")
            if "jetpack.log" in cmd:
                return CommandResult(0, "ERROR    cluster-init stage 'configure' for project 'simkivo' "
                                        "failed with exit code 100\nERROR    Converge failed: x\n", "")
            return await super().run(cmd, check, input)
    p._connect = Nodes
    out = await p.node_problems(SERVER, {"cluster_name": "lab"})
    assert out == ["lab-htc-1: cluster-init stage 'configure' for project 'simkivo' failed with exit code 100",
                   "lab-htc-2: Spot capacity"]


async def test_delete_after_stop_does_not_hang_on_a_stale_node(prov, monkeypatch):
    """Stop then Delete: CycleCloud was already terminating and kept one compute node in
    Termination although its VM was gone; deletion drops the stale record and goes on."""
    p, az = prov

    async def no_wait(_s):
        pass
    monkeypatch.setattr(azmod.asyncio, "sleep", no_wait)

    class Stuck(FakeSSH):
        removed = False

        async def run(self, cmd, check=True, input=None):
            if "SELECT State FROM Cloud.Cluster" in cmd:
                self.commands.append(cmd)
                st = "Terminated" if Stuck.removed else "Termination"
                return CommandResult(0, json.dumps([{"State": st}]), "")
            if "show_nodes" in cmd:
                self.commands.append(cmd)
                return CommandResult(0, json.dumps([{"Name": "scheduler", "State": "Terminated"},
                                                    {"Name": "lab-htc-2", "State": "Termination"}]), "")
            if "remove_node" in cmd:
                Stuck.removed = True
            return await super().run(cmd, check, input)
    p._connect = Stuck
    details = []

    async def progress(step, state, detail):
        details.append(detail)
    await p.delete_cluster(SERVER, {"cluster_name": "lab"}, progress)
    cmds = FakeSSH.sessions[0].commands
    assert not any("terminate_cluster" in c for c in cmds)  # already terminating: not asked again
    assert any("remove_node lab lab-htc-2 --force" in c for c in cmds)
    assert any("delete_cluster lab --force" in c for c in cmds)
    assert any("waiting for lab-htc-2" in d for d in details)
    assert any(c[:2] == ("vm", "list") for c in az.calls)  # removed only once Azure had no VM left


async def test_plain_ubuntu_without_openfoam_has_mpi_and_no_modules(prov, tmp_path):
    p, _ = prov
    (tmp_path / "lab").mkdir(exist_ok=True)
    (tmp_path / "lab" / "known_hosts").write_text("")
    out = await p.create_cluster(SERVER, "lab-slurm", {"install_openfoam": False}, lambda *a: collect([], *a))
    assert "modules" not in out["config"]  # plain Ubuntu has no `module` command: every job would fail
    assert out["config"]["solvers"] == ["opencourant"] and "openmpi-bin" in azmod.MPI_INIT


async def test_ending_an_account_goes_node_by_node_in_order(prov, tmp_path):
    p, _ = prov
    (tmp_path / "lab").mkdir(exist_ok=True)
    done = []

    class Nodes(FakeSSH):
        async def run(self, cmd, check=True, input=None):
            if "SELECT SharedAccess" in cmd:
                return CommandResult(0, '[{"SharedAccess": {"User": {"alice": null}}}]', "")
            if "show_nodes" in cmd:
                return CommandResult(0, json.dumps([
                    {"Name": n, "State": s, "Instance": {"PrivateIp": ip}} for n, s, ip in (
                        ("scheduler", "Started", "10.40.1.5"), ("htc-1", "Started", "10.40.1.6"),
                        ("htc-2", "Terminating", "10.40.1.7"))]), "")
            for what in ("nologin", "scancel", "pkill"):
                if what in cmd:
                    done.append((what, self.kw["host"]))
                    if what == "pkill" and self.kw["host"].endswith(".6"):
                        return CommandResult(7, "", "processes are still running")
            return await super().run(cmd, check, input)
    p._connect = Nodes
    with pytest.raises(CloudError, match="alice may still have .* htc-1: processes are still running"):
        await p.end_account(SERVER, {"cluster_name": "lab"}, "alice")
    assert [w for w, _ in done] == ["nologin", "nologin", "scancel", "pkill", "pkill"]
    assert ("scancel", "10.40.1.5") in done and not any(h == "10.40.1.7" for _, h in done)
