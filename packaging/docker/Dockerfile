# Server mode image for Linux with an NVIDIA card (built for Turing cards such as the T1000, compute 7.5; driver 555 runs CUDA 12.5 at most).
# Build from the repo root:  docker build -f packaging/docker/Dockerfile -t pdfrag:dev .
ARG CUDA=12.5.1
FROM nvidia/cuda:${CUDA}-devel-ubuntu24.04 AS llama
ARG LLAMA=b13335
ARG ARCH=75
RUN apt-get update && apt-get install -y --no-install-recommends git cmake build-essential ca-certificates && rm -rf /var/lib/apt/lists/*
RUN git clone --depth 1 --branch ${LLAMA} https://github.com/ggml-org/llama.cpp /src \
 && cmake -S /src -B /build -DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=${ARCH} -DBUILD_SHARED_LIBS=OFF -DLLAMA_CURL=OFF \
      -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF -DCMAKE_BUILD_TYPE=Release \
 && cmake --build /build --target llama-server -j ${JOBS:-8}

FROM nvidia/cuda:${CUDA}-runtime-ubuntu24.04
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-venv libgl1 libglib2.0-0 libgomp1 ca-certificates \
 && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN UV_PYTHON=/usr/bin/python3 UV_PROJECT_ENVIRONMENT=/opt/venv uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN UV_PYTHON=/usr/bin/python3 UV_PROJECT_ENVIRONMENT=/opt/venv uv sync --frozen --no-dev --no-editable && rm -rf /root/.cache
COPY --from=llama /build/bin/llama-server /opt/llama/llama-server
ENV PDFRAG_HOME=/data PDFRAG_LLAMA=/opt/llama/llama-server PATH=/opt/venv/bin:$PATH NVIDIA_DRIVER_CAPABILITIES=compute,utility
RUN mkdir -p /data && chown ubuntu /data
USER ubuntu
VOLUME /data
ENTRYPOINT ["python", "-m", "pdfrag"]
