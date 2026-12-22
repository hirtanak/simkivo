# Single-node Slurm "cluster" (slurmctld + slurmd) reachable over SSH, for development.
FROM ubuntu:22.04
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
        slurm-wlm munge openssh-server sudo rsync ca-certificates curl \
        openmpi-bin libopenmpi-dev python3 libapr1 acl \
    && rm -rf /var/lib/apt/lists/*
RUN userdel -r ubuntu 2>/dev/null; useradd -m -s /bin/bash -u 1000 hpcuser \
    && useradd -m -s /bin/bash -u 1001 alice && useradd -m -s /bin/bash -u 1002 bob \
    && mkdir -p /var/spool/slurmctld /var/spool/slurmd /var/log/slurm /run/sshd \
    && chown slurm:slurm /var/spool/slurmctld /var/log/slurm \
    && dd if=/dev/urandom of=/etc/munge/munge.key bs=1 count=1024 2>/dev/null \
    && chown munge:munge /etc/munge/munge.key && chmod 400 /etc/munge/munge.key \
    && sed -i 's/^#\?PasswordAuthentication.*/PasswordAuthentication no/' /etc/ssh/sshd_config
# OpenFOAM v2606 (openfoam.com, arm64 + amd64 packages for jammy)
RUN apt-get update && apt-get install -y --no-install-recommends gnupg \
    && mkdir -p /etc/apt/keyrings \
    && curl -fsSL https://dl.openfoam.com/pubkey.gpg | gpg --dearmor -o /etc/apt/keyrings/openfoam.gpg \
    && echo "deb [signed-by=/etc/apt/keyrings/openfoam.gpg] https://dl.openfoam.com/repos/deb jammy main" \
        > /etc/apt/sources.list.d/openfoam.list \
    && apt-get update && apt-get install -y --no-install-recommends openfoam2606-default \
    && rm -rf /var/lib/apt/lists/*
COPY slurm.conf /etc/slurm/slurm.conf.base
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh
EXPOSE 22
ENTRYPOINT ["/entrypoint.sh"]
