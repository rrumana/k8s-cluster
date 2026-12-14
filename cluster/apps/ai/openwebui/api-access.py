import os
import time

from sqlalchemy import MetaData, Table, create_engine, select, update

engine = create_engine(os.environ["DATABASE_URL"], connect_args={"connect_timeout": 5})
policy = {
    "auth.enable_api_keys": True,
    "auth.api_key.endpoint_restrictions": True,
    "auth.api_key.allowed_endpoints": "/api/models,/api/chat/completions",
}
with engine.begin() as conn:
    config = Table("config", MetaData(), autoload_with=conn)
    keys = [*policy, "user.permissions", "ui.default_models"]
    query = select(config.c.key, config.c.value).where(config.c.key.in_(keys))
    current = dict(conn.execute(query.order_by(config.c.key).with_for_update()).tuples().all())
    if current.keys() != set(keys):
        raise RuntimeError("Open WebUI has not seeded the expected API policy settings")
    if current["ui.default_models"] == "DeepSeek-V4.1-Flash-1017":
        policy["ui.default_models"] = "DeepSeek-V4.1-Flash-1214"
    permissions = current["user.permissions"]
    features = permissions["features"]
    policy["user.permissions"] = {
        **permissions, "features": {**features, "api_keys": True},
    }
    for key, value in policy.items():
        if current[key] != value:
            conn.execute(update(config).where(config.c.key == key).values(
                value=value, updated_at=int(time.time()),
            ))
print("Open WebUI personal API key policy reconciled")
