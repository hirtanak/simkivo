# Single-node OpenPBS (server + sched + comm + mom) reachable over SSH, for development.
# Built from source: OpenPBS has no apt package. Ubuntu 22.04 is the newest release it builds on cleanly.
FROM ubuntu:22.04 AS build
ARG OPENPBS_VERSION=23.06.06
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
        gcc g++ make libtool autoconf automake pkg-config ca-certificates curl \
        libhwloc-dev libx11-dev libxt-dev libedit-dev libical-dev ncurses-dev perl \
        postgresql-server-dev-all python3-dev tcl-dev tk-dev swig libexpat-dev \
        libssl-dev libxext-dev libxft-dev libcjson-dev \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /src
RUN curl -fsSL https://github.com/openpbs/openpbs/archive/refs/tags/v${OPENPBS_VERSION}.tar.gz \
        | tar xz --strip-components=1 \
    && ./autogen.sh && ./configure --prefix=/opt/pbs \
    && make -j"$(nproc)" && make install DESTDIR=/stage

FROM ubuntu:22.04
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
        expat libedit2 postgresql postgresql-contrib python3 libpython3.10 sudo tcl tk libical3 \
        libhwloc15 libcjson1 openssh-server rsync ca-certificates curl hostname \
        openmpi-bin libopenmpi-dev libapr1 acl \
    && rm -rf /var/lib/apt/lists/*
COPY --from=build /stage/opt/pbs /opt/pbs
RUN /opt/pbs/libexec/pbs_postinstall \
    && chmod 4755 /opt/pbs/sbin/pbs_iff /opt/pbs/sbin/pbs_rcp \
    && useradd -m -s /bin/bash -u 1000 hpcuser \
    && useradd -m -s /bin/bash -u 1001 alice && useradd -m -s /bin/bash -u 1002 bob \
    && echo 'export PATH=/opt/pbs/bin:$PATH' > /etc/profile.d/pbs.sh \
    && mkdir -p /run/sshd \
    && sed -i 's/^#\?PasswordAuthentication.*/PasswordAuthentication no/' /etc/ssh/sshd_config
# OpenFOAM v2606 (openfoam.com, arm64 + amd64 packages for jammy)
RUN apt-get update && apt-get install -y --no-install-recommends gnupg \
    && mkdir -p /etc/apt/keyrings \
    && curl -fsSL https://dl.openfoam.com/pubkey.gpg | gpg --dearmor -o /etc/apt/keyrings/openfoam.gpg \
    && echo "deb [signed-by=/etc/apt/keyrings/openfoam.gpg] https://dl.openfoam.com/repos/deb jammy main" \
        > /etc/apt/sources.list.d/openfoam.list \
    && apt-get update && apt-get install -y --no-install-recommends openfoam2606-default \
    && rm -rf /var/lib/apt/lists/*
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh
EXPOSE 22
ENTRYPOINT ["/entrypoint.sh"]
