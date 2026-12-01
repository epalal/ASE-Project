"""The standalone frontend: serves the game (the Godot web export in files/) over HTTPS.
The game runs in the browser and talks only to the API Gateway on https://localhost:5005."""

from flask import Flask, jsonify, send_from_directory

GAME_FILES = "files"


def create_app():
    app = Flask(__name__, static_folder=None)

    @app.get("/health")
    def health():
        return jsonify(status="ok")

    @app.get("/")
    def index():
        return send_from_directory(GAME_FILES, "index.html")

    @app.get("/<path:filename>")
    def game_file(filename):
        return send_from_directory(GAME_FILES, filename)  # refuses any path outside files/

    return app
