FROM registry.fedoraproject.org/fedora:43
RUN dnf install -y --setopt=install_weak_deps=False \
      python3 python3-pip ffmpeg-free pulseaudio-utils playerctl \
    && dnf clean all \
    && python3 -m venv /opt/venv
COPY requirements.txt /opt/app/requirements.txt
RUN /opt/venv/bin/python -m pip install --no-cache-dir -r /opt/app/requirements.txt
COPY api.py recorder.py authorize.py verify.py utils.py /opt/app/
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp \
    SPOTIFY_RECORDER_ENV_FILE=/config/.env \
    SPOTIFY_RECORDER_TOKEN_CACHE=/config/token.json
WORKDIR /data
USER 1000:1000
ENTRYPOINT ["python", "/opt/app/api.py"]
