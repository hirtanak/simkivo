#!/bin/bash
set -e
install -d -o hpcuser -g hpcuser -m 700 /home/hpcuser/.ssh
install -o hpcuser -g hpcuser -m 600 /run/keys/authorized_keys /home/hpcuser/.ssh/authorized_keys
ssh-keygen -A >/dev/null

HOST=$(hostname)
cat > /etc/pbs.conf <<EOF
PBS_SERVER=$HOST
PBS_START_SERVER=1
PBS_START_SCHED=1
PBS_START_COMM=1
PBS_START_MOM=1
PBS_EXEC=/opt/pbs
PBS_HOME=/var/spool/pbs
PBS_CORE_LIMIT=unlimited
PBS_SCP=/usr/bin/scp
EOF
echo "\$clienthost $HOST" > /var/spool/pbs/mom_priv/config

/usr/sbin/sshd
/etc/init.d/pbs start
export PATH=/opt/pbs/bin:$PATH
qmgr -c "create node $HOST" 2>/dev/null || true
# the container is capped at 4 CPUs (compose.yaml): schedule one 4-rank job at a time
qmgr -c "set node $HOST resources_available.ncpus = ${PBS_NCPUS:-4}"
qmgr -c "set server job_history_enable = True"
qmgr -c "set server flatuid = True"
qmgr -c "create queue debug queue_type=execution" 2>/dev/null || true
qmgr -c "set queue debug enabled = True"
qmgr -c "set queue debug started = True"
qmgr -c "set server default_queue = debug"
echo "pbs-dev ready: $(pbsnodes -a | grep -m1 'resources_available.ncpus')"
exec tail -F /var/spool/pbs/server_logs/* 2>/dev/null
