import hashlib
import json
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


if __name__ == "__main__":
    process(lambda event: print(json.dumps(event)))
