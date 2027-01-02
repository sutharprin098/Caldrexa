# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
GATEWAY = (ROOT / "supabase" / "functions" / "caldrexa-gateway" / "index.ts").read_text(encoding="utf-8")
MIGRATION = (ROOT / "supabase" / "migrations" / "20261230000000_caldrexa_gateway.sql").read_text(encoding="utf-8")
CONFIG = (ROOT / "supabase" / "config.toml").read_text(encoding="utf-8")


def test_gateway_requires_verified_supabase_user_and_binds_credential_queries():
    assert "verify_jwt = true" in CONFIG
    assert "authClient.auth.getUser(token)" in GATEWAY
    assert '.eq("user_id", userId)' in GATEWAY
    assert "Access-Control-Allow-Origin\": \"*\"" in GATEWAY


def test_provider_credentials_are_encrypted_and_not_granted_to_clients():
    assert 'crypto.subtle.encrypt({ name: "AES-GCM"' in GATEWAY
    assert 'crypto.subtle.decrypt(' in GATEWAY
    assert "ciphertext text not null" in MIGRATION
    assert "alter table public.caldrexa_provider_credentials enable row level security" in MIGRATION
    assert "revoke all on public.caldrexa_provider_credentials from public, anon, authenticated" in MIGRATION
    assert "grant all on public.caldrexa_provider_credentials to service_role" in MIGRATION


def test_gateway_restricts_upstream_hosts_and_enforces_request_quotas():
    assert 'path.includes("..")' in GATEWAY
    assert "upstreamUrl.origin !== route.origin" in GATEWAY
    assert "reserveQuota(userId, provider)" in GATEWAY
    assert "record_caldrexa_gateway_bytes" in GATEWAY
    assert "user monthly quota exceeded" in MIGRATION
    assert "user daily quota exceeded" in MIGRATION
    assert "user rate limit exceeded" in MIGRATION


def test_commercial_catalog_routes_are_fixed_to_documented_hosts_and_paths():
    assert 'maxar: { origin: "https://api.maxar.com", prefix: "/discovery/v1/search", auth: "maxar_api_key" }' in GATEWAY
    assert 'if (route.auth === "maxar_api_key") outboundHeaders.set("maxar-api-key", apiKey);' in GATEWAY
    assert 'airbus: { origin: "https://search.foundation.api.oneatlas.airbus.com", prefix: "/api/v2/opensearch", auth: "airbus_api_key" }' in GATEWAY
    assert 'https://authenticate.foundation.api.oneatlas.airbus.com/auth/realms/IDP/protocol/openid-connect/token' in GATEWAY
    assert 'provider === "airbus" && (method !== "GET" || path !== "/api/v2/opensearch")' in GATEWAY
    assert 'iceye: { origin: "https://platform.iceye.com", prefix: "/api/catalog/v1/items", auth: "iceye_oauth_client" }' in GATEWAY
    assert 'tokenEndpoint.hostname.endsWith(".iceye.com")' in GATEWAY
    assert 'if (route.auth === "iceye_oauth_client") outboundHeaders.set("Authorization", `Bearer ${apiKey}`);' in GATEWAY
    assert 'capella_space: { origin: "https://api.capellaspace.com", prefix: "/catalog/search", auth: "bearer" }' in GATEWAY
    assert 'provider === "maxar" && (method !== "GET" || path !== "/discovery/v1/search")' in GATEWAY
    assert 'provider === "iceye" && (method !== "GET" || path !== "/api/catalog/v1/items")' in GATEWAY
    assert 'provider === "capella_space" && (method !== "POST" || path !== "/catalog/search")' in GATEWAY


def test_gateway_blocks_paid_openrouter_models_and_fallback_paths():
    assert 'model === "openrouter/free" || model.endsWith(":free")' in GATEWAY
    assert "payload.plugins !== undefined || payload.models !== undefined || payload.provider !== undefined" in GATEWAY
    assert "only OpenRouter free models are available through this gateway" in GATEWAY
