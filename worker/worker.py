import hashlib
import json
import os
import signal
import sys
import time


def process(emit, pause=time.sleep):
    digest = hashlib.sha256()
    retained = []
    emit({"kind": "warning", "message": "storage timeout, retry succeeded"})
    for i in range(96):
        block = bytes([i]) * 1048576
        retained.append(block)
        digest.update(block)
        if i % 8 == 0:
            emit({"kind": "progress", "records": i + 1})
        pause(0.05)
    emit({"kind": "complete", "records": 96, "checksum": digest.hexdigest()})


def main(mode=None, emit=None, pause=time.sleep):
    emit = emit or (lambda event: print(json.dumps(event), flush=True))
    mode = mode or os.environ.get("CRASHLENS_WORKER_MODE", "normal")
    if mode == "silent137":
        emit({"kind": "warning", "message": "storage timeout, retry succeeded"})
        emit({"kind": "progress", "records": 1})
        return 137
    if mode == "sigterm":
        emit({"kind": "warning", "message": "storage timeout, retry succeeded"})
        emit({"kind": "progress", "records": 1})
        os.kill(os.getpid(), signal.SIGTERM)
        return 143
    process(emit, pause)
    return 0


if __name__ == "__main__":
    code = main()
    if code:
        sys.exit(code)
