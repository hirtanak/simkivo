# Job image for Kubernetes clusters: OpenFOAM v2606 and Open MPI 4.1.2, as on the dev clusters.
# The solver wrappers and OpenCourant are not in it; they are on the shared volume (Deploy solvers).
#   docker build --platform linux/amd64 -t registry.example.com/simkivo-solver:0.7.3 infra/k8s/solver-image
FROM docker.io/library/ubuntu:22.04
ENV DEBIAN_FRONTEND=noninteractive LANG=C.UTF-8
# the OpenFOAM packages come from download mirrors, one of which may stall: give up early, try again
RUN printf 'Acquire::Retries "8";\nAcquire::http::Timeout "20";\nAcquire::https::Timeout "20";\n' \
        > /etc/apt/apt.conf.d/80-retries \
    && apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates curl gnupg openmpi-bin libopenmpi-dev python3 libapr1 \
    && mkdir -p /etc/apt/keyrings \
    && curl -fsSL --retry 5 https://dl.openfoam.com/pubkey.gpg | gpg --dearmor -o /etc/apt/keyrings/openfoam.gpg \
    && echo "deb [signed-by=/etc/apt/keyrings/openfoam.gpg] https://dl.openfoam.com/repos/deb jammy main" \
        > /etc/apt/sources.list.d/openfoam.list \
    && rm -rf /var/lib/apt/lists/*
RUN apt-get update && apt-get install -y --no-install-recommends openfoam2606-default \
    && rm -rf /var/lib/apt/lists/*
# jobs run as the owner of their directory on the shared volume, who need not exist in here
USER 1000:1000
WORKDIR /tmp
CMD ["bash"]
