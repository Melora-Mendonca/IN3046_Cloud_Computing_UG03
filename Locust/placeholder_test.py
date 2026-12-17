from locust import HttpUser, task, constant_pacing

class PlaceHolderUser(HttpUser):
    host = "http://127.0.0.1:8080"  # the port-forwarded gateway
    wait_time = constant_pacing(1)  # 1 request per simulated user

    # defines the work that the simulated users perform
    @task
    def low_cpu(self):
        self.client.post("/function/low-cpu-use", data="test", headers={"Content-Type": "text/plain"})