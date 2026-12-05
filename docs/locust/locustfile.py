# Kept intentionally unmodified to match production-like Gateway rate limits
# (20/min per IP on /account and /login; 30/min on /monsters and /collection).
# Under higher single-host load, 429 responses (and cascading 401s when
# on_start() fails to obtain a token) confirm that rate limiting protects
# auth endpoints; use low user counts / spawn rates for baseline latency runs.
from locust import HttpUser, task, between
import uuid
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

class GatewayServiceUser(HttpUser):
    host = "https://localhost:5005"
    wait_time = between(1, 3)

    def on_start(self):
        self.client.verify = False

        unique_id = str(uuid.uuid4())[:8]
        self.username = f"user_{unique_id}"
        self.password = "securepassword123"
        self.token = None

        self.client.post("/account", json={
            "username": self.username,
            "password": self.password
        }, name="/account")

        response = self.client.post("/login", json={
            "username": self.username,
            "password": self.password
        }, name="/login")

        if response.status_code == 200:
            data = response.json()
            self.token = data.get("token")

    def get_auth_headers(self):
        if self.token:
            return {"Authorization": f"Bearer {self.token}"}
        return {}

    @task(1)
    def test_auth_endpoint(self):
        self.client.post("/login", json={
            "username": self.username,
            "password": self.password
        }, name="/login (Task)")

    @task(1)
    def test_account_creation(self):
        new_unique_id = str(uuid.uuid4())[:8]
        new_username = f"new_user_{new_unique_id}"
        self.client.post("/account", json={
            "username": new_username,
            "password": "securepassword123"
        }, name="/account (Task)")

    @task(3)
    def get_monsters(self):
        self.client.get("/monsters", name="/monsters")

    @task(2)
    def get_collection(self):
        self.client.get("/collection", headers=self.get_auth_headers(), name="/collection")

    @task(2)
    def get_team(self):
        self.client.get("/team", headers=self.get_auth_headers(), name="/team")

    @task(1)
    def get_challenges(self):
        self.client.get("/challenges", headers=self.get_auth_headers(), name="/challenges")

    @task(1)
    def health_check(self):
        self.client.get("/health", name="/health")