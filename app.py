from flask import Flask, request, jsonify
from werkzeug.utils import secure_filename
import json
import os
import time
import uuid
import boto3
from botocore.client import Config

app = Flask(__name__)

DB_FILE = "messages.json"
MAX_FILE_SIZE_MB = 25

app.config["MAX_CONTENT_LENGTH"] = MAX_FILE_SIZE_MB * 1024 * 1024

VERIFY_TOKEN = os.getenv("VERIFY_TOKEN", "mytoken123")

R2_ACCESS_KEY_ID = os.getenv("R2_ACCESS_KEY_ID")
R2_SECRET_ACCESS_KEY = os.getenv("R2_SECRET_ACCESS_KEY")
R2_BUCKET_NAME = os.getenv("R2_BUCKET_NAME")
R2_ENDPOINT_URL = os.getenv("R2_ENDPOINT_URL")
R2_PUBLIC_BASE_URL = os.getenv("R2_PUBLIC_BASE_URL")


def get_r2_client():
    if not all([
        R2_ACCESS_KEY_ID,
        R2_SECRET_ACCESS_KEY,
        R2_ENDPOINT_URL,
        R2_BUCKET_NAME,
        R2_PUBLIC_BASE_URL
    ]):
        raise Exception("Cloudflare R2 environment variables are missing.")

    return boto3.client(
        "s3",
        endpoint_url=R2_ENDPOINT_URL,
        aws_access_key_id=R2_ACCESS_KEY_ID,
        aws_secret_access_key=R2_SECRET_ACCESS_KEY,
        config=Config(signature_version="s3v4"),
        region_name="auto"
    )


def load_db():
    try:
        if not os.path.exists(DB_FILE):
            return {}

        with open(DB_FILE, "r") as f:
            return json.load(f)

    except Exception:
        return {}


def save_db(data):
    with open(DB_FILE, "w") as f:
        json.dump(data, f, indent=2)


def allowed_file(filename):
    if not filename:
        return False

    if "." not in filename:
        return False

    return True


@app.after_request
def after_request(response):
    response.headers.add("Access-Control-Allow-Origin", "*")
    response.headers.add("Access-Control-Allow-Headers", "Content-Type,Authorization")
    response.headers.add("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
    return response


@app.errorhandler(413)
def file_too_large(error):
    return jsonify({
        "status": "error",
        "message": f"File too large. Maximum allowed size is {MAX_FILE_SIZE_MB} MB."
    }), 413


@app.route("/")
def home():
    return "Server Running", 200


@app.route("/messages/<phone>", methods=["GET"])
def get_messages(phone):
    phone = phone[-10:]
    db = load_db()

    print("📨 FETCHING", phone)
    print("📦 DATA:", db.get(phone, []))

    return jsonify(db.get(phone, []))


@app.route("/save_outgoing", methods=["POST", "OPTIONS"])
def save_outgoing():
    if request.method == "OPTIONS":
        return jsonify({"status": "ok"}), 200

    data = request.json or {}

    phone = data.get("phone", "")[-10:]
    text = data.get("text", "")

    if not phone or not text:
        return jsonify({
            "status": "error",
            "message": "phone and text required"
        }), 400

    db = load_db()

    if phone not in db:
        db[phone] = []

    new_msg = {
        "type": "outgoing",
        "text": text,
        "time": int(time.time())
    }

    db[phone].append(new_msg)
    save_db(db)

    print("✅ OUTGOING SAVED", phone, text)

    return jsonify({
        "status": "success",
        "message": new_msg
    })


@app.route("/upload", methods=["POST", "OPTIONS"])
def upload_file():
    if request.method == "OPTIONS":
        return jsonify({"status": "ok"}), 200

    if "file" not in request.files:
        return jsonify({
            "status": "error",
            "message": "No file uploaded"
        }), 400

    file = request.files["file"]

    if file.filename == "":
        return jsonify({
            "status": "error",
            "message": "Empty filename"
        }), 400

    if not allowed_file(file.filename):
        return jsonify({
            "status": "error",
            "message": "Invalid file. File must have an extension."
        }), 400

    original_name = secure_filename(file.filename)

    ext = original_name.rsplit(".", 1)[1].lower()
    unique_filename = f"{int(time.time())}_{uuid.uuid4().hex}.{ext}"

    try:
        r2_client = get_r2_client()

        file.seek(0)

        r2_client.upload_fileobj(
            file,
            R2_BUCKET_NAME,
            unique_filename,
            ExtraArgs={
                "ContentType": file.content_type or "application/octet-stream"
            }
        )

        public_url = f"{R2_PUBLIC_BASE_URL.rstrip('/')}/{unique_filename}"

        print("📎 FILE UPLOADED TO R2:", original_name)
        print("🔗 FILE URL:", public_url)

        return jsonify({
            "status": "success",
            "filename": original_name,
            "url": public_url
        })

    except Exception as e:
        print("UPLOAD ERROR:", str(e))
        return jsonify({
            "status": "error",
            "message": str(e)
        }), 500


@app.route("/webhook", methods=["GET", "POST"])
def webhook():
    if request.method == "GET":
        token = request.args.get("hub.verify_token")
        challenge = request.args.get("hub.challenge")

        print("🔐 WEBHOOK VERIFY HIT")
        print("TOKEN:", token)

        if token == VERIFY_TOKEN:
            print("✅ WEBHOOK VERIFIED")
            return challenge, 200

        return "Verification failed", 403

    try:
        data = request.json or {}

        print(json.dumps(data, indent=2))

        value = data["entry"][0]["changes"][0]["value"]

        if "messages" not in value:
            print("STATUS WEBHOOK ONLY")
            return "ok", 200

        msg = value["messages"][0]

        phone = msg["from"][-10:]
        text = ""

        if msg.get("type") == "text":
            text = msg.get("text", {}).get("body", "")

        elif msg.get("type") == "image":
            text = "Customer sent an image."

        elif msg.get("type") == "document":
            text = "Customer sent a document."

        elif msg.get("type") == "audio":
            text = "Customer sent an audio message."

        elif msg.get("type") == "video":
            text = "Customer sent a video."

        else:
            text = f"Customer sent a {msg.get('type')} message."

        if not text:
            print("NON-TEXT MESSAGE IGNORED")
            return "ok", 200

        db = load_db()

        if phone not in db:
            db[phone] = []

        db[phone].append({
            "type": "incoming",
            "text": text,
            "time": int(time.time())
        })

        save_db(db)

        print("INCOMING SAVED", phone, text)

    except Exception as e:
        print("WEBHOOK ERROR:", str(e))

    return "ok", 200


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)