"""Start the local HTTP server. No credentials on the command line."""

import uvicorn

if __name__ == "__main__":
    uvicorn.run(
        "novel.server:app",
        host="127.0.0.1",
        port=8765,
        proxy_headers=False,
        access_log=False,
    )
