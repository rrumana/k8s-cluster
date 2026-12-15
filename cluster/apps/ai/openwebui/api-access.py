import asyncio
import os
import time

from sqlalchemy import MetaData, Table, create_engine, select, update

engine = create_engine(os.environ["DATABASE_URL"], connect_args={"connect_timeout": 5})
previous_model = "DeepSeek-V4.1-Flash-1017"
current_model = "DeepSeek-V4.1-Flash-1214"


async def migrate_registered_model():
    from open_webui.models.models import ModelForm, Models

    previous = await Models.get_model_by_id(previous_model)
    if previous is None:
        raise RuntimeError("Unable to load the previous model registration and grants")
    values = previous.model_dump()
    values["id"] = current_model
    if values["name"] == previous_model:
        values["name"] = current_model
    # Open WebUI creates the model, its first history entry and its grants together.
    await Models.insert_new_model(ModelForm.model_validate(values), previous.user_id)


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
    models = Table("model", MetaData(), autoload_with=conn)
    registered = set(conn.scalars(select(models.c.id).where(models.c.id.in_([previous_model, current_model]))))
    if previous_model in registered and current_model not in registered:
        asyncio.run(migrate_registered_model())
    if current["ui.default_models"] == previous_model:
        policy["ui.default_models"] = current_model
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
