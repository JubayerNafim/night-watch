import os

import uvicorn


def main() -> None:
    port = int(os.getenv("PORT", "3000"))
    # workers=1 is mandatory (CONTRACT §10): every session, ledger and gap-buffer
    # lives in this process's memory, so a second worker would serve a divergent
    # copy of the night and duplicate/idempotency guarantees would silently break.
    uvicorn.run("app.main:app", host="0.0.0.0", port=port, workers=1)


if __name__ == "__main__":
    main()
