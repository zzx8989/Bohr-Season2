# CPU-only self-contained 13C NMR (CDCl3) predictor image based on CSP5 (MIT)
FROM registry.dp.tech/dptech/ubuntu:ubuntu24.04-py3.12

USER root

ENV DEBIAN_FRONTEND=noninteractive \
    PIP_NO_CACHE_DIR=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN mkdir -p /opt/solution /opt/solution/models/CSP5-13C /opt/solution/models/CSP5q-13C /root/code

# Install pinned CPU-only PyTorch and runtime dependencies into an isolated venv
# (avoids PEP 668 externally-managed conflicts, bypasses base image /root/.pip/pip.conf
# internal proxy override via PIP_CONFIG_FILE=/dev/null, and guarantees deterministic interpreter path).
RUN python3 -m venv /opt/venv && \
    PIP_CONFIG_FILE=/dev/null /opt/venv/bin/pip install --no-cache-dir --upgrade pip && \
    PIP_CONFIG_FILE=/dev/null /opt/venv/bin/pip install --no-cache-dir \
      --index-url https://download.pytorch.org/whl/cpu \
      torch==2.16.0+cpu && \
    PIP_CONFIG_FILE=/dev/null /opt/venv/bin/pip install --no-cache-dir \
      numpy==2.5.5 \
      pandas==3.1.2 \
      pyarrow==27.0.0 \
      scipy==1.18.1 \
      scikit-learn==1.10.0 \
      tqdm==4.70.2 \
      rdkit==2026.9.3 && \
    PIP_CONFIG_FILE=/dev/null /opt/venv/bin/pip install --no-cache-dir --no-deps csp5==0.3.3

COPY build/run.sh /opt/solution/run.sh
COPY build/predict.py /opt/solution/predict.py
COPY build/symmetry.py /opt/solution/symmetry.py
COPY build/config.json /opt/solution/config.json
COPY build/prior_c13.json /opt/solution/prior_c13.json
COPY build/models/preprocessor_orig.p /opt/solution/models/preprocessor_orig.p
COPY build/models/CSP5-13C/best_model.pt /opt/solution/models/CSP5-13C/best_model.pt
COPY build/models/CSP5q-13C/best_model.pt /opt/solution/models/CSP5q-13C/best_model.pt
COPY build/models/CSP5q-13C/model_metadata.json /opt/solution/models/CSP5q-13C/model_metadata.json

# Guarantee Unix LF endings and executable permission on fixed entrypoint
RUN tr -d '\r' < /opt/solution/run.sh > /opt/solution/run.sh.lf && \
    mv /opt/solution/run.sh.lf /opt/solution/run.sh && \
    chmod 0755 /opt/solution/run.sh && \
    rm -f /root/code/predictions.json

WORKDIR /root/code
