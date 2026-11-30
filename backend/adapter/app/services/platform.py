"""Process-wide platform store on the shared Neo4j driver."""
from app.services.graphiti_client import graphiti_client
from app.services.platform_store import PlatformStore

store = PlatformStore(graphiti_client._driver)
