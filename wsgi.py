"""Entry point for both the development server and a production WSGI server.

Development:
    python wsgi.py

Production (never use Flask's built-in server there -- it is single-threaded and its
debugger allows arbitrary code execution):
    gunicorn wsgi:app          # linux/macos
    waitress-serve wsgi:app    # windows
"""

import os

if __name__ == "__main__":
    # `python wsgi.py` is the development server; a real server importing wsgi:app gets
    # production settings unless APP_ENV says otherwise
    os.environ.setdefault("APP_ENV", "development")

from attendance import create_app  # noqa: E402  (after the line above, which it reads)

# module-level `app` is the name gunicorn and waitress look for in "wsgi:app"
app = create_app()

if __name__ == "__main__":
    # debug comes from the config class, so APP_ENV=production turns it off rather
    # than it being hardcoded
    app.run(debug=app.config["DEBUG"])
