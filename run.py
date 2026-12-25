"""Local development and WSGI entry point for Electrofuse."""

import os
from app import create_app

env_name = os.getenv("FLASK_ENV", "development").lower()
app = create_app(env_name)

if __name__ == "__main__":
    debug_flag = os.getenv("FLASK_DEBUG", "1").strip().lower() in {"1", "true", "yes"}
    app.run(host="127.0.0.1", port=int(os.getenv("PORT", "5000")), debug=debug_flag)

