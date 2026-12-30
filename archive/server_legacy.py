from flask import Flask, request, jsonify
import csv, os

app = Flask(__name__)
CSV_FILE = "weights_log.csv"

if not os.path.exists(CSV_FILE):
    with open(CSV_FILE, "w", newline="") as f:
        csv.writer(f).writerow(["timestamp", "weight"])


@app.route("/data", methods=["POST"])
def receive_data():
    data = request.get_json()
    ts = data.get("timestamp")
    weight = data.get("weight")

    print(f"Received -> Time: {ts} | Weight: {weight}", flush=True)

    with open(CSV_FILE, "a", newline="") as f:
        csv.writer(f).writerow([ts, weight])

    return jsonify({"status": "saved"}), 200


if __name__ == "__main__":
    print("Starting Flask server on port 5000...", flush=True)
    app.run(host="0.0.0.0", port=5000)
