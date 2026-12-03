#!/bin/bash
set -e
# authorized_keys is mounted read-only from the host; copy it with the ownership sshd wants.
install -d -o hpcuser -g hpcuser -m 700 /home/hpcuser/.ssh
install -o hpcuser -g hpcuser -m 600 /run/keys/authorized_keys /home/hpcuser/.ssh/authorized_keys
ssh-keygen -A >/dev/null

# Node definition must match the container's real CPUs/memory.
{ cat /etc/slurm/slurm.conf.base; slurmd -C | head -1; } > /etc/slurm/slurm.conf

install -d -o munge -g munge -m 755 /run/munge
runuser -u munge -- munged
/usr/sbin/sshd
slurmctld
slurmd
echo "slurm-dev ready: $(slurmd -C | head -1)"
exec tail -F /var/log/slurm/slurmctld.log /var/log/slurm/slurmd.log
