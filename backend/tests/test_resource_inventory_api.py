import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from auth import AccessControlMiddleware, Principal
from autonomy.resource_inventory_api import (
    discovery,
    provider_registry,
    router,
)


class FakeProvider:
    provider_name = "aws"

    def get_ec2_instances(self):
        return {
            "resources": [
                {
                    "instance_id": "i-001",
                    "state": "running",
                    "tags": {"Environment": "prod"},
                },
                {
                    "instance_id": "i-002",
                    "state": "stopped",
                },
            ]
        }

    def get_s3_buckets(self):
        return {
            "buckets": [
                {"name": "logs-prod"},
            ]
        }


def make_client():
    # ProviderRegistry intentionally has no clear() API.
    # Replace the module-level registry instance contents through
    # its supported unregister operation when a provider is present.
    if provider_registry.has("aws"):
        provider_registry.unregister("aws")
    provider_registry.register(FakeProvider())

    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def test_inventory_returns_ec2_resources():
    response = make_client().get(
        "/autonomy/resources?provider=aws&resource_type=ec2"
    )

    assert response.status_code == 200
    body = response.json()
    assert body["provider"] == "aws"
    assert body["resource_type"] == "ec2"
    assert body["read_only"] is True
    assert body["count"] == 2
    assert body["resources"][0]["resource_id"] == "i-001"


def test_token_tenant_inventory_matches_tagged_resources_and_hides_untagged():
    class TaggedProvider(FakeProvider):
        def get_ec2_instances(self):
            return {"resources": [
                {"instance_id": "i-a", "tags": {"CloudOpsTenantId": "account-a"}},
                {"instance_id": "i-b", "tags": {"CloudOpsTenantId": "account-b"}},
                {"instance_id": "i-unowned"},
            ]}

    if provider_registry.has("aws"):
        provider_registry.unregister("aws")
    provider_registry.register(TaggedProvider())
    app = FastAPI()
    app.add_middleware(
        AccessControlMiddleware,
        mode="token",
        tokens={"tenant-a": Principal("alice", "reader", "account-a")},
    )
    app.include_router(router)

    response = TestClient(app).get(
        "/autonomy/resources?resource_type=ec2",
        headers={"Authorization": "Bearer tenant-a"},
    )

    assert response.status_code == 200
    assert [item["resource_id"] for item in response.json()["resources"]] == ["i-a"]


def test_inventory_returns_s3_resources():
    response = make_client().get(
        "/autonomy/resources?provider=aws&resource_type=s3"
    )

    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 1
    assert body["resources"][0]["resource_id"] == "logs-prod"


def test_inventory_normalizes_query_case():
    response = make_client().get(
        "/autonomy/resources?provider=AWS&resource_type=EC2"
    )

    assert response.status_code == 200
    assert response.json()["provider"] == "aws"
    assert response.json()["resource_type"] == "ec2"


def test_unknown_provider_returns_400():
    response = make_client().get(
        "/autonomy/resources?provider=azure&resource_type=ec2"
    )

    assert response.status_code == 400


def test_unsupported_resource_type_returns_400():
    response = make_client().get(
        "/autonomy/resources?provider=aws&resource_type=lambda"
    )

    assert response.status_code == 400


def test_inventory_response_is_explicitly_read_only():
    response = make_client().get(
        "/autonomy/resources?provider=aws&resource_type=ec2"
    )

    body = response.json()
    assert body["read_only"] is True
    assert all(item["read_only"] is True for item in body["resources"])


def test_inventory_preserves_resource_attributes():
    response = make_client().get(
        "/autonomy/resources?provider=aws&resource_type=ec2"
    )

    resource = response.json()["resources"][0]
    assert resource["attributes"]["state"] == "running"
    assert resource["attributes"]["tags"] == {"Environment": "prod"}


def test_inventory_empty_result_is_valid():
    class EmptyProvider(FakeProvider):
        def get_ec2_instances(self):
            return {"resources": []}

    if provider_registry.has("aws"):
        provider_registry.unregister("aws")
    provider_registry.register(EmptyProvider())

    app = FastAPI()
    app.include_router(router)
    response = TestClient(app).get(
        "/autonomy/resources?provider=aws&resource_type=ec2"
    )

    assert response.status_code == 200
    assert response.json()["count"] == 0
    assert response.json()["resources"] == []


def test_inventory_search_and_pagination_return_total_and_next_offset():
    class ManyResources(FakeProvider):
        def get_ec2_instances(self):
            return {"resources": [
                {"instance_id": "i-web-1", "name": "web-prod"},
                {"instance_id": "i-db-1", "name": "database"},
                {"instance_id": "i-web-2", "name": "web-stage"},
            ]}

    if provider_registry.has("aws"):
        provider_registry.unregister("aws")
    provider_registry.register(ManyResources())
    app = FastAPI()
    app.include_router(router)
    response = TestClient(app).get(
        "/autonomy/resources?resource_type=ec2&search=WEB&limit=1&offset=1"
    )

    assert response.status_code == 200
    assert response.json()["total"] == 2
    assert response.json()["count"] == 1
    assert response.json()["limit"] == 1
    assert response.json()["offset"] == 1
    assert response.json()["next_offset"] is None
    assert [item["resource_id"] for item in response.json()["resources"]] == ["i-web-2"]


def test_inventory_tenant_filter_is_applied_before_search_and_pagination():
    class TenantResources(FakeProvider):
        def get_ec2_instances(self):
            return {"resources": [
                {"instance_id": "i-match-foreign", "name": "web", "tags": {"CloudOpsTenantId": "account-b"}},
                {"instance_id": "i-owned-1", "name": "web", "tags": {"CloudOpsTenantId": "account-a"}},
                {"instance_id": "i-owned-2", "name": "web", "tags": {"CloudOpsTenantId": "account-a"}},
            ]}

    if provider_registry.has("aws"):
        provider_registry.unregister("aws")
    provider_registry.register(TenantResources())
    app = FastAPI()
    app.add_middleware(
        AccessControlMiddleware,
        mode="token",
        tokens={"tenant-a": Principal("alice", "reader", "account-a")},
    )
    app.include_router(router)
    response = TestClient(app).get(
        "/autonomy/resources?search=web&limit=1&offset=1",
        headers={"Authorization": "Bearer tenant-a"},
    )

    assert response.status_code == 200
    assert response.json()["total"] == 2
    assert [item["resource_id"] for item in response.json()["resources"]] == ["i-owned-2"]


@pytest.mark.parametrize("query", ["limit=0", "limit=501", "offset=-1", "search=" + "x" * 201])
def test_inventory_rejects_invalid_page_and_search_parameters(query):
    app = FastAPI()
    app.include_router(router)
    response = TestClient(app).get(f"/autonomy/resources?{query}")
    assert response.status_code == 422



def test_token_tenant_inventory_filters_s3_using_verified_provider_tags():
    from unittest.mock import Mock

    from autonomy.aws_provider import AWSProvider

    service = Mock()
    service.get_s3_buckets.return_value = {
        "service": "s3",
        "status": "healthy",
        "buckets": [
            {"name": "tenant-a-data"},
            {"name": "tenant-b-data"},
            {"name": "unowned-data"},
        ],
    }
    service.get_s3_bucket_tags.side_effect = [
        {"status": "healthy", "tags": {"CloudOpsTenantId": "account-a"}},
        {"status": "healthy", "tags": {"CloudOpsTenantId": "account-b"}},
        {"status": "healthy", "tags": {}},
    ]

    if provider_registry.has("aws"):
        provider_registry.unregister("aws")
    provider_registry.register(AWSProvider(service=service))
    app = FastAPI()
    app.add_middleware(
        AccessControlMiddleware,
        mode="token",
        tokens={"tenant-a": Principal("alice", "reader", "account-a")},
    )
    app.include_router(router)

    response = TestClient(app).get(
        "/autonomy/resources?resource_type=s3",
        headers={"Authorization": "Bearer tenant-a"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 1
    assert [item["resource_id"] for item in body["resources"]] == [
        "tenant-a-data"
    ]
    assert body["resources"][0]["attributes"]["tags"] == {
        "CloudOpsTenantId": "account-a"
    }
    assert service.get_s3_bucket_tags.call_count == 3


@pytest.mark.parametrize(
    "malformed_response",
    [None, "invalid-response", 42, {"unexpected": "shape"}],
)
def test_inventory_malformed_provider_response_returns_sanitized_503(
    malformed_response,
):
    class MalformedProvider(FakeProvider):
        def get_ec2_instances(self):
            return malformed_response

    if provider_registry.has("aws"):
        provider_registry.unregister("aws")
    provider_registry.register(MalformedProvider())

    app = FastAPI()
    app.include_router(router)
    response = TestClient(app).get(
        "/autonomy/resources?provider=aws&resource_type=ec2"
    )

    assert response.status_code == 503
    assert response.json()["detail"] == "Resource inventory is unavailable"
    assert "invalid-response" not in response.text
