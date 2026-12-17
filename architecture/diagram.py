"""Render the verified local gateway architecture."""

from pathlib import Path

from diagrams import Cluster, Diagram, Edge, Node

OUTPUT = Path(__file__).with_name("llm-gateway")
NODE_STYLE = {
    "shape": "box",
    "style": "rounded,filled",
    "fillcolor": "#ffffff",
    "color": "#64748b",
    "fixedsize": "false",
    "width": "0",
    "height": "0",
    "labelloc": "c",
    "margin": "0.22,0.12",
}


with Diagram(
    "LLM Gateway | Local Architecture",
    filename=str(OUTPUT),
    outformat="png",
    show=False,
    graph_attr={"pad": "0.35", "bgcolor": "#ffffff", "splines": "polyline"},
    node_attr=NODE_STYLE,
):
    client = Node("API client")

    with Cluster("Docker Compose", graph_attr={"bgcolor": "#eff6ff"}):
        gateway = Node("FastAPI gateway\nTeam authentication and routing")
        redis = Node("Redis\nRate limits and token budgets")
        prometheus = Node("Prometheus\nMetrics")
        grafana = Node("Grafana\nDashboard")
        jaeger = Node("Jaeger\nRequest traces")

        gateway >> Edge(label="Check team limits") >> redis
        prometheus >> Edge(label="Scrape /metrics", style="dashed") >> gateway
        grafana >> Edge(label="Query metrics", style="dashed") >> prometheus
        gateway >> Edge(label="OpenTelemetry / OTLP", style="dashed") >> jaeger

    with Cluster("Ollama on macOS", graph_attr={"bgcolor": "#ecfdf5"}):
        primary = Node("Qwen 2.5\nPrimary model")
        fallback = Node("Gemma 3\nFallback model")

    client >> Edge(label="POST /v1/generate") >> gateway
    gateway >> Edge(label="First attempt") >> primary
    gateway >> Edge(label="On timeout or HTTP 5xx", style="dashed") >> fallback
