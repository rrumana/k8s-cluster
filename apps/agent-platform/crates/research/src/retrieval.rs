//! Authenticated, operation-budgeted public MCP gateway.
use axum::{
    Json, Router,
    body::Bytes,
    extract::State,
    http::{HeaderMap, HeaderValue, StatusCode},
    response::{IntoResponse, Response},
    routing::post,
};
use jsonwebtoken::{Algorithm, DecodingKey, Validation, decode, decode_header, jwk::JwkSet};
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::{PgPool, Row};
use std::{
    collections::HashSet,
    sync::{Arc, RwLock},
    time::{Duration, Instant},
};
use uuid::Uuid;

const MAX_REQUEST: usize = 262_144;
const MAX_RESPONSE: usize = 2_097_152;
const TOOLS: &[&str] = &[
    "calculate",
    "research_context",
    "search_papers",
    "get_papers",
    "read_paper",
    "search_public_web",
    "lookup_doi",
    "open_document",
    "paper_outline",
    "read_document",
    "find_in_document",
];

#[derive(Clone)]
pub struct Retrieval {
    db: PgPool,
    client: reqwest::Client,
    issuer: String,
    audience: String,
    atespace: String,
    namespace: String,
    agent: String,
    incremental_agent: Option<String>,
    upstream: String,
    keys: Arc<RwLock<(JwkSet, Instant)>>,
}
pub struct RetrievalConfig {
    pub issuer: String,
    pub audience: String,
    pub ca_pem: Vec<u8>,
    pub atespace: String,
    pub namespace: String,
    pub agent: String,
    pub upstream: String,
    pub allow_loopback_test_upstream: bool,
}
#[derive(Deserialize)]
struct Discovery {
    issuer: String,
    jwks_uri: String,
}
#[derive(Deserialize)]
struct Actor {
    atespace: String,
    #[serde(rename = "actorName")]
    name: String,
    #[serde(rename = "actorUID")]
    uid: String,
}
#[derive(Deserialize)]
struct Claims {
    sub: String,
    aud: Value,
    #[serde(rename = "actor.ate.dev")]
    actor: Actor,
    iat: u64,
    nbf: u64,
    exp: u64,
}

/// Validated checkpoint content. The caller owns insertion and origin fencing.
#[derive(Debug)]
pub(crate) struct ValidatedCheckpoint {
    pub id: Uuid,
    pub content: Value,
    pub digest: String,
}

/// Preserve public MCP tool errors separately from database/transport failures.
#[derive(Debug)]
pub(crate) enum CheckpointError {
    Tool {
        code: &'static str,
        message: &'static str,
    },
    Status(StatusCode),
}
impl From<StatusCode> for CheckpointError {
    fn from(status: StatusCode) -> Self {
        Self::Status(status)
    }
}

/// Validate exact copied quotes and optional cost rows against this packet's
/// current/prior slices. Authentication, run/cancellation/terminal fences and
/// any narrower frozen extraction-input allowlist belong to the caller.
pub(crate) async fn validate_checkpoint(
    tx: &mut sqlx::Transaction<'_, sqlx::Postgres>,
    source_operation_id: Uuid,
    args: &Value,
    adaptive: bool,
) -> Result<ValidatedCheckpoint, CheckpointError> {
    macro_rules! reject_checkpoint {
        ($code:expr, $message:expr) => {
            return Err(CheckpointError::Tool {
                code: $code,
                message: $message,
            })
        };
    }
    let Some(checkpoint_id) = args
        .get("checkpoint_id")
        .and_then(Value::as_str)
        .and_then(|s| Uuid::parse_str(s).ok())
    else {
        reject_checkpoint!(
            "INVALID_CHECKPOINT_ID",
            "Use a stable UUID for checkpoint_id."
        );
    };
    let Some(claims) = args.get("claims").and_then(Value::as_array) else {
        reject_checkpoint!("INVALID_CLAIM", "Provide a claims array.");
    };
    if claims.is_empty() {
        reject_checkpoint!(
            "EMPTY_CLAIMS",
            "Save a checkpoint only after reading a source and identifying a supported claim."
        );
    }
    if claims.len() > 64
        || serde_json::to_vec(args)
            .map_err(|_| StatusCode::BAD_REQUEST)?
            .len()
            > 262_144
    {
        reject_checkpoint!(
            "INVALID_CLAIM",
            "Checkpoint exceeds the claim or byte limit."
        );
    }
    let mut claim_ids = std::collections::HashSet::new();
    for claim in claims {
        let Some(claim_id) = claim
            .get("id")
            .and_then(Value::as_str)
            .filter(|s| !s.trim().is_empty() && s.len() <= 512)
        else {
            reject_checkpoint!("INVALID_CLAIM", "Each claim needs a nonempty unique id.");
        };
        if !claim_ids.insert(claim_id) {
            reject_checkpoint!(
                "INVALID_CLAIM",
                "Claim IDs must be unique within the checkpoint."
            );
        }
        let Some(statement) = claim.get("statement").and_then(Value::as_str) else {
            reject_checkpoint!("INVALID_CLAIM", "Each claim needs a statement.");
        };
        if statement.trim().is_empty() || statement.len() > 8000 {
            reject_checkpoint!(
                "INVALID_CLAIM",
                "Claim statement must be nonempty and within 8000 bytes."
            );
        }
        let Some(supports) = claim.get("supports").and_then(Value::as_array) else {
            reject_checkpoint!("INVALID_CLAIM", "Each claim needs a supports array.");
        };
        if supports.is_empty() || supports.len() > 32 {
            reject_checkpoint!(
                "INVALID_CLAIM",
                "Each claim needs one to 32 exact passage supports."
            );
        }
        for support in supports {
            let Some(passage_id) = support.get("passage_id").and_then(Value::as_str) else {
                reject_checkpoint!(
                    "INVALID_PASSAGE_ID",
                    "Use a pass_ ID returned by read_document or read_paper, not a URL or document ID."
                );
            };
            if passage_id.len() != 69
                || !passage_id.starts_with("pass_")
                || !passage_id[5..]
                    .bytes()
                    .all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase())
            {
                reject_checkpoint!(
                    "INVALID_PASSAGE_ID",
                    "Use a pass_ ID returned by read_document or read_paper, not a URL or document ID."
                );
            }
            let Some(quote) = support.get("quote").and_then(Value::as_str) else {
                reject_checkpoint!(
                    "QUOTE_NOT_FOUND",
                    "Supply an exact nonempty quote from the copied passage."
                );
            };
            if quote.trim().is_empty() || quote.len() > 8000 {
                reject_checkpoint!(
                    "QUOTE_NOT_FOUND",
                    "Supply an exact nonempty quote from the copied passage."
                );
            }
            let passages: Vec<Value> = sqlx::query_scalar("SELECT p.passage FROM research_passages p JOIN research_packet_operations source ON source.operation_id=p.operation_id JOIN research_packet_operations current_op ON current_op.operation_id=$1 WHERE source.run_id=current_op.run_id AND source.revision=current_op.revision AND source.cycle=current_op.cycle AND source.packet_id=current_op.packet_id AND source.slice<=current_op.slice AND p.passage_id=$2")
                .bind(source_operation_id).bind(passage_id).fetch_all(&mut **tx).await.map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
            if passages.is_empty() {
                reject_checkpoint!(
                    "PASSAGE_NOT_FOUND",
                    "Read this source passage first; only passages copied for this packet can support a claim."
                );
            }
            if !passages.iter().any(|p| {
                p.get("untrusted_source_text")
                    .and_then(Value::as_str)
                    .is_some_and(|text| text.contains(quote))
            }) {
                reject_checkpoint!(
                    "QUOTE_NOT_FOUND",
                    "The quote must match copied passage text exactly."
                );
            }
        }
    }
    if args.get("cost_calculation").is_some() {
        reject_checkpoint!(
            "INVALID_ESTIMATE",
            "Supply estimate inputs only; calculation output is server generated."
        );
    }
    let mut content = args.clone();
    if let Some(estimates) = args.get("estimates") {
        let inputs = json!({"estimates":estimates});
        let calculated = match if adaptive {
            crate::quantitative::calculate_costs_for_policy(&inputs, true)
        } else {
            crate::quantitative::calculate_costs(&inputs)
        } {
            Ok(v) => v,
            Err(reason) => reject_checkpoint!("INVALID_ESTIMATE", reason),
        };
        for estimate in calculated["estimates"]
            .as_array()
            .ok_or(StatusCode::BAD_REQUEST)?
        {
            for id in estimate["claim_ids"]
                .as_array()
                .ok_or(StatusCode::BAD_REQUEST)?
            {
                if !id.as_str().is_some_and(|s| claim_ids.contains(s)) {
                    reject_checkpoint!(
                        "INVALID_ESTIMATE",
                        "Each estimate must reference a claim ID in this checkpoint."
                    );
                }
            }
        }
        content["cost_calculation"] = calculated;
    }
    let digest = format!(
        "{:x}",
        Sha256::digest(serde_json::to_vec(&content).map_err(|_| StatusCode::BAD_REQUEST)?)
    );
    Ok(ValidatedCheckpoint {
        id: checkpoint_id,
        content,
        digest,
    })
}

impl Retrieval {
    /// Load trusted keys at startup. Use a dedicated audience and the Substrate CA.
    pub async fn new(
        db: PgPool,
        config: RetrievalConfig,
    ) -> Result<Self, Box<dyn std::error::Error + Send + Sync>> {
        let RetrievalConfig {
            issuer,
            audience,
            ca_pem,
            atespace,
            namespace,
            agent,
            upstream,
            allow_loopback_test_upstream,
        } = config;
        let i = url::Url::parse(&issuer)?;
        if i.scheme() != "https"
            || i.host_str().is_none()
            || !i.username().is_empty()
            || i.password().is_some()
            || i.query().is_some()
            || i.fragment().is_some()
            || audience.is_empty()
            || audience == "kagent-runtime"
            || atespace.is_empty()
            || namespace.is_empty()
            || agent.is_empty()
        {
            return Err("invalid retrieval configuration".into());
        }
        let test_upstream = url::Url::parse(&upstream).ok().is_some_and(|url| {
            allow_loopback_test_upstream
                && url.scheme() == "http"
                && url.path() == "/mcp"
                && url.username().is_empty()
                && url.password().is_none()
                && url.query().is_none()
                && url.fragment().is_none()
                && url
                    .host_str()
                    .and_then(|host| {
                        host.trim_matches(['[', ']'])
                            .parse::<std::net::IpAddr>()
                            .ok()
                    })
                    .is_some_and(|ip| ip.is_loopback())
        });
        if upstream != "http://kagent-research.agent-research.svc.cluster.local:8000/mcp"
            && !test_upstream
        {
            return Err("invalid retrieval upstream".into());
        }
        let certs = reqwest::Certificate::from_pem_bundle(&ca_pem)?;
        if certs.is_empty() {
            return Err("empty retrieval CA bundle".into());
        }
        let mut builder = reqwest::Client::builder().tls_built_in_root_certs(false);
        for cert in certs {
            builder = builder.add_root_certificate(cert);
        }
        let client = builder
            .redirect(reqwest::redirect::Policy::none())
            .timeout(Duration::from_secs(300))
            .build()?;
        let d: Discovery = client
            .get(format!(
                "{}/.well-known/openid-configuration",
                issuer.trim_end_matches('/')
            ))
            .send()
            .await?
            .error_for_status()?
            .json()
            .await?;
        let jwks = url::Url::parse(&d.jwks_uri)?;
        if d.issuer != issuer
            || jwks.scheme() != "https"
            || jwks.origin() != i.origin()
            || !jwks.username().is_empty()
            || jwks.password().is_some()
            || jwks.query().is_some()
            || jwks.fragment().is_some()
        {
            return Err("untrusted discovery document".into());
        }
        let keys = client
            .get(jwks.clone())
            .send()
            .await?
            .error_for_status()?
            .json::<JwkSet>()
            .await?;
        let keys = Arc::new(RwLock::new((keys, Instant::now())));
        let background_keys = keys.clone();
        let background_client = client.clone();
        tokio::spawn(async move {
            let mut interval = tokio::time::interval(Duration::from_secs(60));
            interval.tick().await;
            loop {
                interval.tick().await;
                if let Ok(response) = background_client.get(jwks.clone()).send().await
                    && let Ok(response) = response.error_for_status()
                    && let Ok(fresh) = response.json::<JwkSet>().await
                    && let Ok(mut lock) = background_keys.write()
                {
                    *lock = (fresh, Instant::now());
                }
            }
        });
        Ok(Self {
            db,
            client,
            issuer,
            audience,
            atespace,
            namespace,
            agent,
            incremental_agent: None,
            upstream,
            keys,
        })
    }
    pub fn with_incremental_agent(mut self, name: String) -> Result<Self, &'static str> {
        if name.trim().is_empty() || name == self.agent {
            return Err("incremental retrieval agent must be distinct");
        }
        self.incremental_agent = Some(name);
        Ok(self)
    }
    pub fn router(self) -> Router {
        Router::new().route("/mcp", post(handle)).with_state(self)
    }
    fn identity(&self, headers: &HeaderMap) -> Option<(String, String)> {
        let mut values = headers.get_all("authorization").iter();
        let token = values.next()?.to_str().ok()?.strip_prefix("Bearer ")?;
        if values.next().is_some() || token.len() > 16384 {
            return None;
        }
        let h = decode_header(token).ok()?;
        if !matches!(
            h.alg,
            Algorithm::RS256 | Algorithm::RS384 | Algorithm::RS512 | Algorithm::ES256
        ) {
            return None;
        }
        let keys = self.keys.read().ok()?;
        if keys.1.elapsed() > Duration::from_secs(300) {
            return None;
        }
        let jwk = keys.0.find(&h.kid?)?;
        if jwk.common.public_key_use.as_ref() != Some(&jsonwebtoken::jwk::PublicKeyUse::Signature)
            || format!("{:?}", jwk.common.key_algorithm?) != format!("{:?}", h.alg)
        {
            return None;
        }
        let mut v = Validation::new(h.alg);
        v.set_issuer(&[&self.issuer]);
        v.set_audience(&[&self.audience]);
        v.validate_nbf = true;
        v.leeway = 30;
        v.required_spec_claims = ["exp", "nbf", "iat", "iss", "aud", "sub"]
            .into_iter()
            .map(str::to_owned)
            .collect::<HashSet<_>>();
        let c = decode::<Claims>(token, &DecodingKey::from_jwk(jwk).ok()?, &v)
            .ok()?
            .claims;
        let now = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .ok()?
            .as_secs();
        let runtime_audience = c.aud == "kagent-runtime"
            || c.aud
                .as_array()
                .is_some_and(|a| a.iter().any(|x| x == "kagent-runtime"));
        if runtime_audience
            || c.actor.atespace != self.atespace
            || c.actor.uid.is_empty()
            || c.actor.uid.len() > 256
            || c.sub != format!("actor/{}/{}", c.actor.atespace, c.actor.name)
            || c.iat > now.saturating_add(30)
            || c.iat > c.exp
            || c.nbf > c.exp
        {
            return None;
        }
        let session = c.actor.name.strip_prefix("session-")?;
        if Uuid::parse_str(session).ok()?.to_string() != session {
            return None;
        }
        Some((session.to_owned(), c.actor.uid))
    }
}
async fn handle(State(s): State<Retrieval>, headers: HeaderMap, body: Bytes) -> Response {
    if body.len() > MAX_REQUEST {
        return StatusCode::PAYLOAD_TOO_LARGE.into_response();
    }
    let Some((session, uid)) = s.identity(&headers) else {
        return StatusCode::UNAUTHORIZED.into_response();
    };
    let Ok(request) = serde_json::from_slice::<Value>(&body) else {
        return StatusCode::BAD_REQUEST.into_response();
    };
    let mcp = headers
        .get("mcp-session-id")
        .and_then(|v| v.to_str().ok())
        .and_then(|v| Uuid::parse_str(v).ok());
    match s.process(&session, &uid, mcp, request).await {
        Ok((Some(value), id)) => {
            let mut r = (StatusCode::OK, Json(value)).into_response();
            if let Some(id) = id {
                r.headers_mut().insert(
                    "mcp-session-id",
                    HeaderValue::from_str(&id.to_string()).unwrap(),
                );
            }
            r
        }
        Ok((None, _)) => StatusCode::ACCEPTED.into_response(),
        Err(status) => status.into_response(),
    }
}
impl Retrieval {
    async fn process(
        &self,
        session: &str,
        uid: &str,
        mcp: Option<Uuid>,
        request: Value,
    ) -> Result<(Option<Value>, Option<Uuid>), StatusCode> {
        if request.get("jsonrpc").and_then(Value::as_str) != Some("2.0") {
            return Err(StatusCode::BAD_REQUEST);
        }
        let method = request
            .get("method")
            .and_then(Value::as_str)
            .ok_or(StatusCode::BAD_REQUEST)?;
        if !matches!(
            method,
            "initialize" | "ping" | "tools/list" | "tools/call" | "notifications/initialized"
        ) {
            return Err(StatusCode::FORBIDDEN);
        }
        let id = request.get("id");
        if method != "notifications/initialized"
            && !id.is_some_and(|v| v.is_string() || v.is_i64() || v.is_u64())
        {
            return Err(StatusCode::BAD_REQUEST);
        }
        let tool = if method == "tools/call" {
            let name = request
                .pointer("/params/name")
                .and_then(Value::as_str)
                .ok_or(StatusCode::BAD_REQUEST)?;
            if !TOOLS.contains(&name)
                && !matches!(
                    name,
                    "research_checkpoint"
                        | "research_budget"
                        | "research_costs"
                        | "research_progress"
                )
            {
                return Err(StatusCode::FORBIDDEN);
            }
            Some(name)
        } else {
            None
        };
        let search = matches!(tool, Some("search_public_web" | "search_papers"));
        let mut tx = self
            .db
            .begin()
            .await
            .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
        let rows = sqlx::query("SELECT o.id,b.actor_uid FROM agent_operations o JOIN runs r ON r.id=o.run_id JOIN research_search_budgets b ON b.operation_id=o.id AND b.run_id=o.run_id WHERE o.session_id=$1 AND o.agent_namespace=$2 AND ((o.agent_name=$3 AND NOT EXISTS(SELECT 1 FROM research_packet_operations p WHERE p.operation_id=o.id)) OR (o.agent_name=$4 AND EXISTS(SELECT 1 FROM research_packet_operations p WHERE p.operation_id=o.id))) AND o.status IN ('submitted','running','uncertain') AND NOT o.cancel_requested AND r.state->>'status'='running' AND o.instruction_revision = (r.state->>'revision')::bigint AND NOT EXISTS(SELECT 1 FROM research_cancellations c WHERE c.run_id=o.run_id) FOR UPDATE OF r,o,b")
            .bind(session).bind(&self.namespace).bind(&self.agent).bind(&self.incremental_agent).fetch_all(&mut *tx).await.map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
        if rows.len() != 1 {
            return Err(StatusCode::FORBIDDEN);
        }
        let row = &rows[0];
        let op: Uuid = row.get("id");
        let pinned: Option<String> = row.get("actor_uid");
        if pinned.as_deref().is_some_and(|p| p != uid)
            || (pinned.is_none() && method != "initialize")
        {
            return Err(StatusCode::FORBIDDEN);
        }
        let mcp_id = if method == "initialize" {
            if mcp.is_some() {
                return Err(StatusCode::BAD_REQUEST);
            }
            let count: i64 = sqlx::query_scalar(
                "SELECT count(*) FROM research_mcp_sessions WHERE operation_id=$1",
            )
            .bind(op)
            .fetch_one(&mut *tx)
            .await
            .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
            if count >= 128 {
                return Err(StatusCode::TOO_MANY_REQUESTS);
            }
            if pinned.is_none() {
                sqlx::query("UPDATE research_search_budgets SET actor_uid=$2 WHERE operation_id=$1 AND actor_uid IS NULL").bind(op).bind(uid).execute(&mut *tx).await.map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
            }
            let id = Uuid::new_v4();
            sqlx::query(
                "INSERT INTO research_mcp_sessions(id,operation_id,actor_uid) VALUES($1,$2,$3)",
            )
            .bind(id)
            .bind(op)
            .bind(uid)
            .execute(&mut *tx)
            .await
            .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
            id
        } else {
            let id = mcp.ok_or(StatusCode::BAD_REQUEST)?;
            let valid: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM research_mcp_sessions WHERE id=$1 AND operation_id=$2 AND actor_uid=$3)").bind(id).bind(op).bind(uid).fetch_one(&mut *tx).await.map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
            if !valid {
                return Err(StatusCode::FORBIDDEN);
            }
            id
        };
        let incremental: bool = sqlx::query_scalar(
            "SELECT EXISTS(SELECT 1 FROM research_packet_operations WHERE operation_id=$1)",
        )
        .bind(op)
        .fetch_one(&mut *tx)
        .await
        .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
        let adaptive: bool = if incremental {
            sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM agent_operations o JOIN research_phase_receipts r ON r.run_id=o.run_id AND o.step_key='phase-'||encode(sha256(convert_to(r.idempotency_key,'UTF8')),'hex') WHERE o.id=$1 AND r.request->>'phase'='research' AND r.request->>'adaptive_research'='true')")
            .bind(op).fetch_one(&mut *tx).await.map_err(|_|StatusCode::SERVICE_UNAVAILABLE)?
        } else {
            false
        };
        if tool == Some("research_progress") {
            if !incremental {
                return Err(StatusCode::FORBIDDEN);
            }
            let (reason, retry_after) = slice_block_reason(&mut tx, op).await?;
            let row=sqlx::query("SELECT b.search_limit,b.searches_used,b.turn_limit,b.turns_used,b.token_limit,b.tokens_reserved,b.tokens_actual,p.tool_admissions FROM research_packet_budgets b JOIN research_packet_operations p USING(run_id,revision,cycle,packet_id) WHERE p.operation_id=$1")
                .bind(op).fetch_one(&mut *tx).await.map_err(|_|StatusCode::SERVICE_UNAVAILABLE)?;
            let checkpoints: i64 = sqlx::query_scalar(
                "SELECT count(*) FROM research_checkpoints WHERE operation_id=$1",
            )
            .bind(op)
            .fetch_one(&mut *tx)
            .await
            .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
            let mut detail = json!({"blocked":reason.is_some(),"reason":reason,"retry_after_seconds":retry_after,"saved_checkpoints":checkpoints,"searches_used":row.get::<i32,_>("searches_used"),"search_limit":row.get::<i32,_>("search_limit"),"turns_used":row.get::<i32,_>("turns_used"),"turn_limit":row.get::<i32,_>("turn_limit"),"tokens_reserved":row.get::<i64,_>("tokens_reserved"),"token_limit":row.get::<i64,_>("token_limit"),"tool_admissions":row.get::<i32,_>("tool_admissions"),"tool_limit":48});
            if adaptive {
                detail["tokens_actual"] = json!(row.get::<i64, _>("tokens_actual"));
            }
            tx.commit()
                .await
                .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
            return Ok((
                Some(
                    json!({"jsonrpc":"2.0","id":id,"result":{"isError":false,"content":[{"type":"text","text":detail.to_string()}],"structuredContent":detail}}),
                ),
                None,
            ));
        }
        if tool == Some("research_costs") {
            if !incremental {
                return Err(StatusCode::FORBIDDEN);
            }
            let args = request
                .pointer("/params/arguments")
                .ok_or(StatusCode::BAD_REQUEST)?;
            let result = if adaptive {
                crate::quantitative::calculate_costs_for_policy(args, true)
            } else {
                crate::quantitative::calculate_costs(args)
            };
            let detail = match result {
                Ok(v) => v,
                Err(reason) => {
                    tx.rollback()
                        .await
                        .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
                    return Ok((
                        Some(tool_error(
                            request["id"].clone(),
                            "INVALID_ESTIMATE",
                            reason,
                        )),
                        None,
                    ));
                }
            };
            tx.commit()
                .await
                .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
            return Ok((
                Some(
                    json!({"jsonrpc":"2.0","id":id,"result":{"isError":false,"content":[{"type":"text","text":detail.to_string()}],"structuredContent":detail}}),
                ),
                None,
            ));
        }
        if tool == Some("research_budget") {
            if !incremental {
                return Err(StatusCode::FORBIDDEN);
            }
            let args = request
                .pointer("/params/arguments")
                .ok_or(StatusCode::BAD_REQUEST)?;
            let turn_id = args
                .get("turn_id")
                .and_then(Value::as_str)
                .and_then(|s| Uuid::parse_str(s).ok())
                .ok_or(StatusCode::BAD_REQUEST)?;
            if args.get("action").and_then(Value::as_str) == Some("settle") {
                if !adaptive {
                    return Err(StatusCode::FORBIDDEN);
                }
                let get = |key: &str| {
                    args.get(key)
                        .and_then(Value::as_u64)
                        .and_then(|v| i64::try_from(v).ok())
                        .ok_or(StatusCode::BAD_REQUEST)
                };
                let prompt = get("prompt_tokens")?;
                let output = get("output_tokens")?;
                let total = get("total_tokens")?;
                if total == 0 || prompt.checked_add(output) != Some(total) {
                    return Err(StatusCode::BAD_REQUEST);
                }
                let row=sqlx::query("SELECT response,reserved_tokens,reserved_input,reserved_output FROM research_turn_reservations WHERE operation_id=$1 AND turn_id=$2 FOR UPDATE")
                    .bind(op).bind(turn_id).fetch_optional(&mut *tx).await.map_err(|_|StatusCode::SERVICE_UNAVAILABLE)?.ok_or(StatusCode::BAD_REQUEST)?;
                let response: Value = row.get("response");
                let reserved: Option<i64> = row.get("reserved_tokens");
                let input_limit: Option<i64> = row.get("reserved_input");
                let output_limit: Option<i64> = row.get("reserved_output");
                if response.get("allowed").and_then(Value::as_bool) != Some(true)
                    || reserved.is_none_or(|n| total > n)
                    || input_limit.is_none_or(|n| prompt > n)
                    || output_limit.is_none_or(|n| output > n)
                {
                    return Err(StatusCode::BAD_REQUEST);
                }
                let prior:Option<(i64,i64,i64)>=sqlx::query_as("SELECT prompt_tokens,output_tokens,total_tokens FROM research_turn_usage WHERE operation_id=$1 AND turn_id=$2")
                    .bind(op).bind(turn_id).fetch_optional(&mut *tx).await.map_err(|_|StatusCode::SERVICE_UNAVAILABLE)?;
                if let Some(prior) = prior {
                    if prior != (prompt, output, total) {
                        return Err(StatusCode::CONFLICT);
                    }
                } else {
                    sqlx::query("INSERT INTO research_turn_usage(operation_id,turn_id,prompt_tokens,output_tokens,total_tokens) VALUES($1,$2,$3,$4,$5)")
                        .bind(op).bind(turn_id).bind(prompt).bind(output).bind(total).execute(&mut *tx).await.map_err(|_|StatusCode::SERVICE_UNAVAILABLE)?;
                    sqlx::query("UPDATE research_packet_budgets b SET tokens_reserved=tokens_reserved-$2+$3,tokens_actual=tokens_actual+$3 FROM research_packet_operations p WHERE p.operation_id=$1 AND (b.run_id,b.revision,b.cycle,b.packet_id)=(p.run_id,p.revision,p.cycle,p.packet_id)")
                        .bind(op).bind(reserved.unwrap()).bind(total).execute(&mut *tx).await.map_err(|_|StatusCode::SERVICE_UNAVAILABLE)?;
                }
                tx.commit()
                    .await
                    .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
                let detail = json!({"settled":true,"total_tokens":total});
                return Ok((
                    Some(
                        json!({"jsonrpc":"2.0","id":id,"result":{"isError":false,"content":[{"type":"text","text":detail.to_string()}],"structuredContent":detail}}),
                    ),
                    None,
                ));
            }
            if args
                .get("action")
                .is_some_and(|v| v.as_str() != Some("reserve"))
            {
                return Err(StatusCode::BAD_REQUEST);
            }
            let input = args
                .get("input_token_bound")
                .and_then(Value::as_u64)
                .filter(|n| *n <= 8_000_000)
                .ok_or(StatusCode::BAD_REQUEST)?;
            let output = args
                .get("output_token_bound")
                .and_then(Value::as_u64)
                .filter(|n| *n == 8192)
                .ok_or(StatusCode::BAD_REQUEST)?;
            let total = i64::try_from(input + output).map_err(|_| StatusCode::BAD_REQUEST)?;
            let hash =
                Sha256::digest(serde_json::to_vec(args).map_err(|_| StatusCode::BAD_REQUEST)?)
                    .to_vec();
            let prior: Option<(Vec<u8>, Value)> = sqlx::query_as("SELECT request_hash,response FROM research_turn_reservations WHERE operation_id=$1 AND turn_id=$2")
                .bind(op).bind(turn_id).fetch_optional(&mut *tx).await.map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
            let mut detail = if let Some((old_hash, mut response)) = prior {
                if old_hash != hash {
                    return Err(StatusCode::CONFLICT);
                }
                let elapsed:Option<f64>=sqlx::query_scalar("SELECT EXTRACT(EPOCH FROM (now()-started_at))::float8 FROM agent_operations WHERE id=$1")
                    .bind(op).fetch_one(&mut *tx).await.map_err(|_|StatusCode::SERVICE_UNAVAILABLE)?;
                let elapsed = elapsed.ok_or(StatusCode::FORBIDDEN)?.max(0.0);
                response["remaining_seconds"] = json!((600.0 - elapsed).max(0.0).floor() as u64);
                if elapsed >= if adaptive { 300.0 } else { 240.0 } {
                    response["closing"] = json!(true);
                }
                if adaptive && elapsed >= 480.0 {
                    response["finalizing"] = json!(true);
                }
                if elapsed >= 600.0 {
                    response["allowed"] = json!(false);
                    response["reason"] = json!("slice_deadline");
                }
                response
            } else {
                let budget = sqlx::query("SELECT b.run_id,b.turn_limit,b.turns_used,b.token_limit,b.tokens_reserved FROM research_packet_budgets b JOIN research_packet_operations p USING(run_id,revision,cycle,packet_id) WHERE p.operation_id=$1 FOR UPDATE OF b")
                    .bind(op).fetch_one(&mut *tx).await.map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
                let run_id: Uuid = budget.get("run_id");
                let turns: i32 = budget.get("turns_used");
                let turn_limit: i32 = budget.get("turn_limit");
                let tokens: i64 = budget.get("tokens_reserved");
                let token_limit: i64 = budget.get("token_limit");
                let operation_turns: i64 = sqlx::query_scalar("SELECT count(*) FROM research_turn_reservations WHERE operation_id=$1 AND response->>'allowed'='true'")
                    .bind(op).fetch_one(&mut *tx).await.map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
                let elapsed: Option<f64> = sqlx::query_scalar("SELECT EXTRACT(EPOCH FROM (now()-started_at))::float8 FROM agent_operations WHERE id=$1")
                    .bind(op).fetch_one(&mut *tx).await.map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
                let elapsed = elapsed.ok_or(StatusCode::FORBIDDEN)?.max(0.0);
                let (run_turns, run_tokens): (i64,i64) = sqlx::query_as("SELECT COALESCE(sum(turns_used),0)::bigint,COALESCE(sum(tokens_reserved),0)::bigint FROM research_packet_budgets WHERE run_id=$1")
                    .bind(run_id).fetch_one(&mut *tx).await.map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
                let reason = if elapsed >= 600.0 {
                    "slice_deadline"
                } else if operation_turns >= if adaptive { 16 } else { 8 } {
                    "slice_turn_limit"
                } else if turns >= turn_limit || run_turns >= 256 {
                    "turn_limit"
                } else if tokens.saturating_add(total) > token_limit
                    || run_tokens.saturating_add(total) > 8_000_000
                {
                    "token_limit"
                } else {
                    ""
                };
                let allowed = reason.is_empty();
                if allowed {
                    sqlx::query("UPDATE research_packet_budgets b SET turns_used=turns_used+1,tokens_reserved=tokens_reserved+$2 FROM research_packet_operations p WHERE p.operation_id=$1 AND (b.run_id,b.revision,b.cycle,b.packet_id)=(p.run_id,p.revision,p.cycle,p.packet_id)")
                        .bind(op).bind(total).execute(&mut *tx).await.map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
                }
                let admitted_turns = operation_turns + i64::from(allowed);
                let mut detail = json!({"allowed":allowed,"reason":reason,"closing":elapsed>=if adaptive {300.0} else {240.0} || admitted_turns>=if adaptive {10} else {6},
                    "remaining_seconds":((600.0-elapsed).max(0.0).floor() as u64),
                    "turns_remaining":(turn_limit-turns-i32::from(allowed)).max(0),"tokens_remaining":(token_limit-tokens-if allowed {total} else {0}).max(0)});
                if adaptive {
                    detail["finalizing"] = json!(elapsed >= 480.0 || admitted_turns >= 14);
                }
                sqlx::query("INSERT INTO research_turn_reservations(operation_id,turn_id,request_hash,response,reserved_tokens,reserved_input,reserved_output) VALUES($1,$2,$3,$4,$5,$6,$7)")
                    .bind(op).bind(turn_id).bind(hash).bind(&detail).bind((adaptive && allowed).then_some(total)).bind((adaptive && allowed).then_some(input as i64)).bind((adaptive && allowed).then_some(output as i64)).execute(&mut *tx).await.map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
                detail
            };
            if adaptive {
                let (turns,passages,checkpoints):(i64,i64,i64)=sqlx::query_as("SELECT (SELECT count(*) FROM research_turn_reservations WHERE operation_id=$1 AND response->>'allowed'='true'),(SELECT count(*) FROM research_passages WHERE operation_id=$1),(SELECT count(*) FROM research_checkpoints WHERE operation_id=$1)")
                    .bind(op).fetch_one(&mut *tx).await.map_err(|_|StatusCode::SERVICE_UNAVAILABLE)?;
                detail["slice_turns_remaining"] = json!((16 - turns).max(0));
                detail["saved_passages"] = json!(passages);
                detail["saved_checkpoints"] = json!(checkpoints);
            }
            tx.commit()
                .await
                .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
            return Ok((
                Some(
                    json!({"jsonrpc":"2.0","id":id,"result":{"isError":false,"content":[{"type":"text","text":detail.to_string()}],"structuredContent":detail}}),
                ),
                None,
            ));
        }
        if tool == Some("research_checkpoint") {
            if !incremental {
                return Err(StatusCode::FORBIDDEN);
            }
            macro_rules! reject_checkpoint {
                ($code:expr,$message:expr) => {{
                    tx.rollback()
                        .await
                        .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
                    return Ok((
                        Some(tool_error(request["id"].clone(), $code, $message)),
                        None,
                    ));
                }};
            }
            let args = request
                .pointer("/params/arguments")
                .ok_or(StatusCode::BAD_REQUEST)?;
            let ValidatedCheckpoint {
                id: checkpoint_id,
                content,
                digest,
            } = match validate_checkpoint(&mut tx, op, args, adaptive).await {
                Ok(validated) => validated,
                Err(CheckpointError::Tool { code, message }) => {
                    reject_checkpoint!(code, message);
                }
                Err(CheckpointError::Status(status)) => return Err(status),
            };
            sqlx::query("INSERT INTO research_checkpoints(id,operation_id,content,digest) VALUES($1,$2,$3,$4) ON CONFLICT DO NOTHING")
                .bind(checkpoint_id).bind(op).bind(&content).bind(&digest).execute(&mut *tx).await.map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
            let saved: Option<(Uuid, Value, String)> = sqlx::query_as(
                "SELECT operation_id,content,digest FROM research_checkpoints WHERE id=$1",
            )
            .bind(checkpoint_id)
            .fetch_optional(&mut *tx)
            .await
            .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
            if saved != Some((op, content, digest.clone())) {
                reject_checkpoint!(
                    "CHECKPOINT_ID_CONFLICT",
                    "Reuse a checkpoint ID only with the exact same content."
                );
            }
            tx.commit()
                .await
                .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
            let detail = json!({"checkpoint":format!("checkpoint:{checkpoint_id}"),"digest":digest,"notice":"Exact quote provenance only; source claims are not independently verified."});
            return Ok((
                Some(
                    json!({"jsonrpc":"2.0","id":id,"result":{"isError":false,"content":[{"type":"text","text":detail.to_string()}],"structuredContent":detail}}),
                ),
                None,
            ));
        }
        let mut ledger = None;
        if incremental && tool == Some("open_document") {
            let (reason, retry) = slice_block_reason(&mut tx, op).await?;
            if let Some(reason) = reason {
                tx.commit()
                    .await
                    .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
                let detail = json!({"code":"RESEARCH_NO_PROGRESS","reason":reason,"retry_after_seconds":retry,"message":"Stop this slice and checkpoint existing supported evidence; do not rephrase blocked requests."});
                return Ok((
                    Some(
                        json!({"jsonrpc":"2.0","id":id,"result":{"isError":true,"content":[{"type":"text","text":detail.to_string()}],"structuredContent":{"error":detail}}}),
                    ),
                    None,
                ));
            }
        }
        if search {
            let request_id =
                serde_json::to_string(id.unwrap()).map_err(|_| StatusCode::BAD_REQUEST)?;
            if request_id.len() > 256 {
                return Err(StatusCode::BAD_REQUEST);
            }
            let hash =
                Sha256::digest(serde_json::to_vec(&request).map_err(|_| StatusCode::BAD_REQUEST)?)
                    .to_vec();
            let prior = sqlx::query("SELECT request_hash,response FROM research_search_requests WHERE operation_id=$1 AND mcp_session_id=$2 AND request_id=$3").bind(op).bind(mcp_id).bind(&request_id).fetch_optional(&mut *tx).await.map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
            if let Some(row) = prior {
                if row.get::<Vec<u8>, _>("request_hash") != hash {
                    return Err(StatusCode::CONFLICT);
                }
                let response = row.get::<Option<Value>, _>("response");
                tx.commit()
                    .await
                    .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
                return Ok((
                    Some(response.unwrap_or_else(|| {
                        tool_error(
                            request["id"].clone(),
                            "SEARCH_OUTCOME_UNCERTAIN",
                            "The previous search may still be running; use existing findings.",
                        )
                    })),
                    None,
                ));
            }
            if incremental {
                let (reason, retry) = slice_block_reason(&mut tx, op).await?;
                if let Some(reason) = reason {
                    tx.commit()
                        .await
                        .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
                    let detail = json!({"code":"RESEARCH_NO_PROGRESS","reason":reason,"retry_after_seconds":retry,"message":"Stop this slice and checkpoint existing supported evidence; do not rephrase blocked requests."});
                    return Ok((
                        Some(
                            json!({"jsonrpc":"2.0","id":id,"result":{"isError":true,"content":[{"type":"text","text":detail.to_string()}],"structuredContent":{"error":detail}}}),
                        ),
                        None,
                    ));
                }
            }
            let updated = sqlx::query("UPDATE research_search_budgets SET used=used+1 WHERE operation_id=$1 AND used < search_limit").bind(op).execute(&mut *tx).await.map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
            if updated.rows_affected() == 0 {
                tx.commit()
                    .await
                    .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
                return Ok((
                    Some(tool_error(
                        request["id"].clone(),
                        "SEARCH_BUDGET_EXHAUSTED",
                        "Search budget exhausted. Finish with existing findings; reading sources remains available.",
                    )),
                    None,
                ));
            }
            if incremental {
                let charged = sqlx::query("UPDATE research_packet_budgets b SET searches_used=searches_used+1 FROM research_packet_operations p WHERE p.operation_id=$1 AND (b.run_id,b.revision,b.cycle,b.packet_id)=(p.run_id,p.revision,p.cycle,p.packet_id) AND b.searches_used<b.search_limit")
                    .bind(op).execute(&mut *tx).await.map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
                if charged.rows_affected() == 0 {
                    tx.rollback()
                        .await
                        .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
                    return Ok((
                        Some(tool_error(
                            request["id"].clone(),
                            "SEARCH_BUDGET_EXHAUSTED",
                            "Packet search budget exhausted. Finish with existing findings; reading sources remains available.",
                        )),
                        None,
                    ));
                }
            }
            sqlx::query("INSERT INTO research_search_requests(operation_id,mcp_session_id,request_id,request_hash) VALUES($1,$2,$3,$4)").bind(op).bind(mcp_id).bind(&request_id).bind(hash).execute(&mut *tx).await.map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
            ledger = Some(request_id);
        }
        if incremental && tool.is_some() {
            // Count external tool admissions before dispatch, under the same
            // run lock as cancellation. Retried reads consume another slot;
            // search retries have already returned their durable replay above.
            let admitted=sqlx::query("UPDATE research_packet_operations SET tool_admissions=tool_admissions+1 WHERE operation_id=$1 AND tool_admissions<48")
                .bind(op).execute(&mut *tx).await.map_err(|_|StatusCode::SERVICE_UNAVAILABLE)?;
            if admitted.rows_affected() == 0 {
                tx.rollback()
                    .await
                    .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
                return Ok((
                    Some(tool_error(
                        request["id"].clone(),
                        "TOOL_ADMISSION_EXHAUSTED",
                        "The slice tool limit is exhausted. Finish using existing evidence and save a checkpoint.",
                    )),
                    None,
                ));
            }
        }
        let upstream_timeout = if incremental && tool.is_some() {
            let elapsed:Option<f64>=sqlx::query_scalar("SELECT EXTRACT(EPOCH FROM (now()-started_at))::float8 FROM agent_operations WHERE id=$1")
                .bind(op).fetch_one(&mut *tx).await.map_err(|_|StatusCode::SERVICE_UNAVAILABLE)?;
            let remaining = 600.0 - elapsed.ok_or(StatusCode::FORBIDDEN)?.max(0.0);
            if remaining <= 0.0 {
                tx.rollback()
                    .await
                    .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
                return Ok((
                    Some(tool_error(
                        request["id"].clone(),
                        "SLICE_TIME_LIMIT",
                        "The slice deadline has passed. Save any existing checkpoint and stop.",
                    )),
                    None,
                ));
            }
            Some(Duration::from_secs_f64(remaining.min(300.0)))
        } else {
            None
        };
        tx.commit()
            .await
            .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
        let mut upstream_request = self
            .client
            .post(&self.upstream)
            .header("accept", "application/json")
            .json(&request);
        if let Some(timeout) = upstream_timeout {
            upstream_request = upstream_request.timeout(timeout);
        }
        let sent = upstream_request.send().await;
        let mut response = match sent {
            Ok(response) => response,
            Err(_) => {
                if incremental {
                    self.record_transport_failure(op, tool, &request).await?;
                }
                return Err(StatusCode::BAD_GATEWAY);
            }
        };
        if !response.status().is_success() {
            if incremental {
                self.record_transport_failure(op, tool, &request).await?;
            }
            return Err(StatusCode::BAD_GATEWAY);
        }
        if response.status() == reqwest::StatusCode::ACCEPTED {
            return Ok((None, None));
        }
        if response
            .content_length()
            .is_some_and(|n| n > MAX_RESPONSE as u64)
        {
            return Err(StatusCode::BAD_GATEWAY);
        }
        let mut bytes = Vec::new();
        while let Some(chunk) = response
            .chunk()
            .await
            .map_err(|_| StatusCode::BAD_GATEWAY)?
        {
            if chunk.len() > MAX_RESPONSE.saturating_sub(bytes.len()) {
                return Err(StatusCode::BAD_GATEWAY);
            }
            bytes.extend_from_slice(&chunk);
        }
        let mut output: Value =
            serde_json::from_slice(&bytes).map_err(|_| StatusCode::BAD_GATEWAY)?;
        if output.get("jsonrpc").and_then(Value::as_str) != Some("2.0") || output.get("id") != id {
            return Err(StatusCode::BAD_GATEWAY);
        }
        let mut new_passage = false;
        if incremental
            && tool == Some("read_paper")
            && output.pointer("/result/isError").and_then(Value::as_bool) == Some(false)
        {
            crate::evidence::normalize_paper_response(&mut output)
                .ok_or(StatusCode::BAD_GATEWAY)?;
        }
        if (matches!(tool, Some("read_document" | "read_paper"))
            || (adaptive && tool == Some("find_in_document")))
            && output.pointer("/result/isError").and_then(Value::as_bool) == Some(false)
        {
            // A renewable operation must durably copy the actual returned bytes
            // before the agent can rely on an evictable upstream passage ID.
            let mut tx = self
                .db
                .begin()
                .await
                .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
            let incremental: bool = sqlx::query_scalar(
                "SELECT EXISTS(SELECT 1 FROM research_packet_operations WHERE operation_id=$1)",
            )
            .bind(op)
            .fetch_one(&mut *tx)
            .await
            .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
            if incremental {
                let current: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM agent_operations o JOIN runs r ON r.id=o.run_id WHERE o.id=$1 AND o.status IN ('submitted','running','uncertain') AND NOT o.cancel_requested AND r.state->>'status'='running' AND o.instruction_revision=(r.state->>'revision')::bigint AND NOT EXISTS(SELECT 1 FROM research_cancellations c WHERE c.run_id=o.run_id) FOR UPDATE OF r,o)")
                    .bind(op).fetch_one(&mut *tx).await.map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
                if !current {
                    return Err(StatusCode::FORBIDDEN);
                }
                let passages = if tool == Some("find_in_document") {
                    crate::evidence::find_passages_from_response(&output)
                        .ok_or(StatusCode::BAD_GATEWAY)?
                } else {
                    vec![
                        crate::evidence::passage_from_response(&output)
                            .ok_or(StatusCode::BAD_GATEWAY)?,
                    ]
                };
                for passage in passages {
                    let passage_id = passage["passage_id"]
                        .as_str()
                        .ok_or(StatusCode::BAD_GATEWAY)?;
                    let inserted=sqlx::query("INSERT INTO research_passages(operation_id,passage_id,passage) VALUES($1,$2,$3) ON CONFLICT DO NOTHING")
                    .bind(op).bind(passage_id).bind(&passage).execute(&mut *tx).await.map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
                    new_passage |= inserted.rows_affected() == 1;
                    let saved: Value = sqlx::query_scalar(
                    "SELECT passage FROM research_passages WHERE operation_id=$1 AND passage_id=$2",
                )
                .bind(op)
                .bind(passage_id)
                .fetch_one(&mut *tx)
                .await
                .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
                    if saved != passage {
                        return Err(StatusCode::CONFLICT);
                    }
                }
            }
            tx.commit()
                .await
                .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
        }
        if incremental
            && matches!(
                tool,
                Some(
                    "search_public_web"
                        | "search_papers"
                        | "open_document"
                        | "read_document"
                        | "read_paper"
                        | "find_in_document"
                )
            )
        {
            let params = request.get("params").ok_or(StatusCode::BAD_REQUEST)?;
            let digest =
                Sha256::digest(serde_json::to_vec(params).map_err(|_| StatusCode::BAD_REQUEST)?)
                    .to_vec();
            let failed = output.pointer("/result/isError").and_then(Value::as_bool) == Some(true);
            let structured = output.pointer("/result/structuredContent/error");
            let parsed = output
                .pointer("/result/content/0/text")
                .and_then(Value::as_str)
                .and_then(|s| serde_json::from_str::<Value>(s).ok());
            let detail = structured.or_else(|| parsed.as_ref().and_then(|v| v.get("error")));
            let code = detail
                .and_then(|v| v.get("code"))
                .and_then(Value::as_str)
                .filter(|s| {
                    !s.is_empty()
                        && s.len() <= 128
                        && s.bytes()
                            .all(|b| b.is_ascii_uppercase() || b.is_ascii_digit() || b == b'_')
                });
            let retry = detail
                .and_then(|v| v.get("retry_after_seconds"))
                .and_then(Value::as_i64)
                .filter(|v| (0..=86400).contains(v))
                .map(|v| v as i32);
            let outcome = if failed {
                "error"
            } else if new_passage {
                "passage"
            } else if parsed
                .as_ref()
                .and_then(|v| v.get("status"))
                .and_then(Value::as_str)
                == Some("empty")
            {
                "empty"
            } else {
                "ok"
            };
            sqlx::query("INSERT INTO research_tool_outcomes(operation_id,tool,request_hash,outcome,error_code,retry_after_seconds) VALUES($1,$2,$3,$4,$5,$6)")
                .bind(op).bind(tool.unwrap()).bind(digest).bind(outcome).bind(code).bind(retry).execute(&self.db).await.map_err(|_|StatusCode::SERVICE_UNAVAILABLE)?;
        }
        if method == "tools/list" {
            let tools = output
                .pointer_mut("/result/tools")
                .and_then(Value::as_array_mut)
                .ok_or(StatusCode::BAD_GATEWAY)?;
            tools.retain(|tool| {
                tool.get("name")
                    .and_then(Value::as_str)
                    .is_some_and(|name| TOOLS.contains(&name))
            });
            if incremental {
                tools.push(json!({"name":"research_budget","description":"Runtime-only turn reservation; not for model invocation.","inputSchema":{"type":"object","properties":{"action":{"type":"string"},"turn_id":{"type":"string"},"input_token_bound":{"type":"integer"},"output_token_bound":{"type":"integer"},"prompt_tokens":{"type":"integer"},"output_tokens":{"type":"integer"},"total_tokens":{"type":"integer"}},"required":["turn_id"]}}));
                tools.push(crate::quantitative::tool_schema_for_policy(adaptive));
                tools.push(json!({"name":"research_progress","description":"Inspect this work slice's saved checkpoints, budgets and observed no-progress state; does not infer provider-wide health.","inputSchema":{"type":"object","properties":{},"additionalProperties":false}}));
                let estimates =
                    crate::quantitative::tool_schema_for_policy(adaptive)["inputSchema"]["properties"]["estimates"]
                        .clone();
                tools.push(json!({"name":"research_checkpoint","description":"Persist claims supported by exact copied passage text. Use pass_ IDs returned by read_document, read_paper or find_in_document, never document IDs or URLs; quote must be an exact substring. Optional estimates are recalculated and linked to claim IDs. Quote provenance does not prove the claim.","inputSchema":{"type":"object","properties":{"checkpoint_id":{"type":"string","format":"uuid","description":"Stable UUID; reuse for exact retry"},"claims":{"type":"array","minItems":1,"maxItems":64,"items":{"type":"object","properties":{"id":{"type":"string","minLength":1,"maxLength":512},"statement":{"type":"string","minLength":1,"maxLength":8000},"supports":{"type":"array","minItems":1,"maxItems":32,"items":{"type":"object","properties":{"passage_id":{"type":"string","pattern":"^pass_[0-9a-f]{64}$"},"quote":{"type":"string","minLength":1,"maxLength":8000}},"required":["passage_id","quote"]}}},"required":["id","statement","supports"]}},"estimates":estimates},"required":["checkpoint_id","claims"]}}));
            }
        }
        if let Some(request_id) = ledger {
            sqlx::query("UPDATE research_search_requests SET response=$4 WHERE operation_id=$1 AND mcp_session_id=$2 AND request_id=$3 AND response IS NULL").bind(op).bind(mcp_id).bind(request_id).bind(&output).execute(&self.db).await.map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;
        }
        Ok((Some(output), (method == "initialize").then_some(mcp_id)))
    }
    async fn record_transport_failure(
        &self,
        op: Uuid,
        tool: Option<&str>,
        request: &Value,
    ) -> Result<(), StatusCode> {
        if let Some(tool) = tool.filter(|name| {
            matches!(
                *name,
                "search_public_web"
                    | "search_papers"
                    | "open_document"
                    | "read_document"
                    | "read_paper"
            )
        }) {
            let digest = Sha256::digest(
                serde_json::to_vec(request.get("params").ok_or(StatusCode::BAD_REQUEST)?)
                    .map_err(|_| StatusCode::BAD_REQUEST)?,
            )
            .to_vec();
            sqlx::query("INSERT INTO research_tool_outcomes(operation_id,tool,request_hash,outcome,error_code) VALUES($1,$2,$3,'error','UPSTREAM_TRANSPORT')")
                .bind(op).bind(tool).bind(digest).execute(&self.db).await.map_err(|_|StatusCode::SERVICE_UNAVAILABLE)?;
        }
        Ok(())
    }
}
pub(crate) async fn slice_block_reason(
    tx: &mut sqlx::Transaction<'_, sqlx::Postgres>,
    op: Uuid,
) -> Result<(Option<&'static str>, Option<i32>), StatusCode> {
    let rows=sqlx::query("SELECT id,tool,request_hash,outcome,error_code,retry_after_seconds FROM research_tool_outcomes WHERE operation_id=$1 AND tool IN ('search_public_web','search_papers','open_document','read_document','read_paper') ORDER BY id DESC LIMIT 3")
        .bind(op).fetch_all(&mut **tx).await.map_err(|_|StatusCode::SERVICE_UNAVAILABLE)?;
    if rows.len() < 3 {
        return Ok((None, None));
    }
    let oldest: i64 = rows[2].get("id");
    let new_passage:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM research_tool_outcomes WHERE operation_id=$1 AND id>$2 AND outcome='passage')")
        .bind(op).bind(oldest).fetch_one(&mut **tx).await.map_err(|_|StatusCode::SERVICE_UNAVAILABLE)?;
    if new_passage {
        return Ok((None, None));
    }
    let first_hash: Vec<u8> = rows[0].get("request_hash");
    let first_tool: String = rows[0].get("tool");
    let same_search = matches!(first_tool.as_str(), "search_public_web" | "search_papers")
        && rows.iter().all(|r| {
            r.get::<String, _>("tool") == first_tool
                && r.get::<Vec<u8>, _>("request_hash") == first_hash
        });
    let error: Option<String> = rows[0].get("error_code");
    let same_failure = error.is_some()
        && rows.iter().all(|r| {
            r.get::<String, _>("outcome") == "error"
                && r.get::<Option<String>, _>("error_code") == error
        });
    let retry = rows
        .iter()
        .filter_map(|r| r.get::<Option<i32>, _>("retry_after_seconds"))
        .max();
    if same_failure {
        Ok((Some("repeated_retrieval_failure"), retry))
    } else if same_search {
        Ok((Some("repeated_search_without_new_passage"), retry))
    } else {
        Ok((None, None))
    }
}
fn tool_error(id: Value, code: &str, message: &str) -> Value {
    let detail = json!({"code":code,"message":message,"retryable":false});
    json!({"jsonrpc":"2.0","id":id,"result":{"isError":true,"content":[{"type":"text","text":json!({"error":detail}).to_string()}],"structuredContent":{"error":detail}}})
}

#[cfg(test)]
mod tests {
    use super::*;
    use sqlx::postgres::PgPoolOptions;
    use std::sync::atomic::{AtomicUsize, Ordering};

    fn test_gateway(db: PgPool, upstream: String) -> Retrieval {
        Retrieval {
            db,
            client: reqwest::Client::new(),
            issuer: "https://idp.example".into(),
            audience: "retrieval".into(),
            atespace: "kagent".into(),
            namespace: "kagent".into(),
            agent: "investigator".into(),
            incremental_agent: Some("incremental".into()),
            upstream,
            keys: Arc::new(RwLock::new((
                serde_json::from_value(json!({"keys":[]})).unwrap(),
                Instant::now(),
            ))),
        }
    }
    #[tokio::test]
    async fn forged_or_missing_actor_token_is_rejected() {
        let db = PgPoolOptions::new()
            .connect_lazy("postgres://test:test@localhost/test")
            .unwrap();
        let gateway = test_gateway(db, String::new());
        assert!(gateway.identity(&HeaderMap::new()).is_none());
        let mut headers = HeaderMap::new();
        headers.insert(
            "authorization",
            HeaderValue::from_static("Bearer eyJhbGciOiJub25lIn0.eyJzdWIiOiJmb3JnZWQifQ."),
        );
        assert!(gateway.identity(&headers).is_none());
    }
    #[tokio::test]
    async fn actor_signature_audience_and_identity_are_checked() {
        let db = PgPoolOptions::new()
            .connect_lazy("postgres://test:test@localhost/test")
            .unwrap();
        let gateway = test_gateway(db, String::new());
        let keys: JwkSet = serde_json::from_value(json!({"keys":[{"kty":"RSA","n":"yRE6rHuNR0QbHO3H3Kt2pOKGVhQqGZXInOduQNxXzuKlvQTLUTv4l4sggh5_CYYi_cvI-SXVT9kPWSKXxJXBXd_4LkvcPuUakBoAkfh-eiFVMh2VrUyWyj3MFl0HTVF9KwRXLAcwkREiS3npThHRyIxuy0ZMeZfxVL5arMhw1SRELB8HoGfG_AtH89BIE9jDBHZ9dLelK9a184zAf8LwoPLxvJb3Il5nncqPcSfKDDodMFBIMc4lQzDKL5gvmiXLXB1AGLm8KBjfE8s3L5xqi-yUod-j8MtvIj812dkS4QMiRVN_by2h3ZY8LYVGrqZXZTcgn2ujn8uKjXLZVD5TdQ","e":"AQAB","kid":"rsa01","alg":"RS256","use":"sig"}]})).unwrap();
        *gateway.keys.write().unwrap() = (keys, Instant::now());
        let now = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_secs();
        let session = Uuid::new_v4();
        let mut claims = json!({"iss":"https://idp.example","aud":["retrieval"],"sub":format!("actor/kagent/session-{session}"),"iat":now,"nbf":now,"exp":now+300,"actor.ate.dev":{"atespace":"kagent","actorName":format!("session-{session}"),"actorUID":"uid"}});
        let mut header = jsonwebtoken::Header::new(Algorithm::RS256);
        header.kid = Some("rsa01".into());
        // This public fixture key comes from jsonwebtoken's own test suite and is never a credential.
        let key = jsonwebtoken::EncodingKey::from_rsa_pem(include_bytes!(
            "../tests/fixtures/public_test_rsa_key.pem"
        ))
        .unwrap();
        let authorize = |value: &Value| {
            let token = jsonwebtoken::encode(&header, value, &key).unwrap();
            let mut h = HeaderMap::new();
            h.insert(
                "authorization",
                HeaderValue::from_str(&format!("Bearer {token}")).unwrap(),
            );
            h
        };
        assert_eq!(
            gateway.identity(&authorize(&claims)),
            Some((session.to_string(), "uid".into()))
        );
        let mut token = jsonwebtoken::encode(&header, &claims, &key).unwrap();
        let signature_start = token.rfind('.').unwrap() + 1;
        token.replace_range(
            signature_start..signature_start + 1,
            if &token[signature_start..signature_start + 1] == "A" {
                "B"
            } else {
                "A"
            },
        );
        let mut forged = HeaderMap::new();
        forged.insert(
            "authorization",
            HeaderValue::from_str(&format!("Bearer {token}")).unwrap(),
        );
        assert!(gateway.identity(&forged).is_none());
        claims["aud"] = json!(["retrieval", "kagent-runtime"]);
        assert!(gateway.identity(&authorize(&claims)).is_none());
        claims["aud"] = json!(["other"]);
        assert!(gateway.identity(&authorize(&claims)).is_none());
        claims["aud"] = json!(["retrieval"]);
        claims["actor.ate.dev"]["atespace"] = json!("other");
        assert!(gateway.identity(&authorize(&claims)).is_none());
        claims["actor.ate.dev"]["atespace"] = json!("kagent");
        claims["exp"] = json!(now - 60);
        assert!(gateway.identity(&authorize(&claims)).is_none());
    }
    #[tokio::test]
    #[ignore = "requires a disposable empty PostgreSQL DATABASE_URL"]
    async fn checkpoint_validation_and_extraction_origin_are_scoped() {
        async fn validate(
            db: &PgPool,
            source: Uuid,
            args: &Value,
        ) -> Result<ValidatedCheckpoint, CheckpointError> {
            let mut tx = db.begin().await.unwrap();
            let result = validate_checkpoint(&mut tx, source, args, true).await;
            tx.rollback().await.unwrap();
            result
        }
        fn tool_error(result: Result<ValidatedCheckpoint, CheckpointError>, expected: &str) {
            match result.unwrap_err() {
                CheckpointError::Tool { code, .. } => assert_eq!(code, expected),
                other => panic!("unexpected checkpoint error: {other:?}"),
            }
        }
        fn database_code(error: sqlx::Error, expected: &str) {
            assert_eq!(
                error.as_database_error().unwrap().code().as_deref(),
                Some(expected)
            );
        }
        let db = PgPoolOptions::new()
            .max_connections(4)
            .connect(&std::env::var("DATABASE_URL").unwrap())
            .await
            .unwrap();
        sqlx::raw_sql("CREATE TABLE agent_operations(id uuid PRIMARY KEY); CREATE TABLE research_packet_operations(operation_id uuid PRIMARY KEY REFERENCES agent_operations(id),run_id uuid NOT NULL,revision bigint NOT NULL,cycle integer NOT NULL,packet_id text NOT NULL,slice integer NOT NULL); CREATE TABLE research_passages(operation_id uuid REFERENCES research_packet_operations(operation_id),passage_id text NOT NULL,passage jsonb NOT NULL); CREATE TABLE research_checkpoints(id uuid PRIMARY KEY,operation_id uuid NOT NULL REFERENCES agent_operations(id),content jsonb NOT NULL,digest text NOT NULL); CREATE FUNCTION research_immutable() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'immutable'; END $$;")
            .execute(&db).await.unwrap();
        let run = Uuid::new_v4();
        let other_run = Uuid::new_v4();
        let sources = [
            (Uuid::new_v4(), run, 1_i64, 1_i32, "packet", 0_i32),
            (Uuid::new_v4(), run, 1, 1, "packet", 1),
            (Uuid::new_v4(), run, 1, 1, "other-packet", 0),
            (Uuid::new_v4(), other_run, 1, 1, "packet", 0),
            (Uuid::new_v4(), run, 2, 1, "packet", 0),
            (Uuid::new_v4(), run, 1, 2, "packet", 0),
            (Uuid::new_v4(), run, 1, 1, "packet", 2),
        ];
        let mut passage_ids = Vec::new();
        for (index, (id, run, revision, cycle, packet, slice)) in sources.iter().enumerate() {
            sqlx::query("INSERT INTO agent_operations VALUES($1)")
                .bind(id)
                .execute(&db)
                .await
                .unwrap();
            sqlx::query("INSERT INTO research_packet_operations VALUES($1,$2,$3,$4,$5,$6)")
                .bind(id)
                .bind(run)
                .bind(revision)
                .bind(cycle)
                .bind(packet)
                .bind(slice)
                .execute(&db)
                .await
                .unwrap();
            let passage = format!("pass_{index:064x}");
            sqlx::query("INSERT INTO research_passages VALUES($1,$2,$3)")
                .bind(id)
                .bind(&passage)
                .bind(json!({"untrusted_source_text":"An exact café quote."}))
                .execute(&db)
                .await
                .unwrap();
            passage_ids.push(passage);
        }
        let source = sources[1].0;
        let legacy_id = Uuid::new_v4();
        sqlx::query("INSERT INTO research_checkpoints VALUES($1,$2,'{}',$3)")
            .bind(legacy_id)
            .bind(source)
            .bind("a".repeat(64))
            .execute(&db)
            .await
            .unwrap();
        sqlx::raw_sql(include_str!(
            "../../../migrations/0018_evidence_extraction.sql"
        ))
        .execute(&db)
        .await
        .unwrap();
        let legacy_origin: Option<Uuid> = sqlx::query_scalar(
            "SELECT extraction_operation_id FROM research_checkpoints WHERE id=$1",
        )
        .bind(legacy_id)
        .fetch_one(&db)
        .await
        .unwrap();
        assert_eq!(legacy_origin, None);

        let args = json!({"checkpoint_id":Uuid::new_v4(),"claims":[{"id":"claim","statement":"Observed","supports":[{"passage_id":passage_ids[0],"quote":"café"}]}],"estimates":[{"id":"cost","component":"wiring","scenario":"upgrade","basis":"incremental","unit":"circuit","unit_type":"per_unit","quantity_unit":"circuit","include_in_total":true,"low_cents":100,"high_cents":200,"quantity":2,"geography":"test","as_of":"2026","inclusions":[],"exclusions":[],"assumptions":[],"claim_ids":["claim"]}]});
        let validated = validate(&db, source, &args).await.unwrap();
        assert_eq!(validated.content["cost_calculation"]["schema_version"], 2);
        assert_eq!(
            validated.content["cost_calculation"]["estimates"][0]["total_low_cents"],
            200
        );
        // A terminal source may use its own copied passage or an earlier slice
        // of exactly the same packet, never another packet or a future slice.
        let mut own_passage = args.clone();
        own_passage["claims"][0]["supports"][0]["passage_id"] = json!(passage_ids[1]);
        validate(&db, source, &own_passage).await.unwrap();
        for passage in &passage_ids[2..] {
            let mut foreign = args.clone();
            foreign["claims"][0]["supports"][0]["passage_id"] = json!(passage);
            tool_error(validate(&db, source, &foreign).await, "PASSAGE_NOT_FOUND");
        }
        tool_error(
            validate(&db, Uuid::new_v4(), &args).await,
            "PASSAGE_NOT_FOUND",
        );
        let mut wrong_quote = args.clone();
        wrong_quote["claims"][0]["supports"][0]["quote"] = json!("cafe");
        tool_error(validate(&db, source, &wrong_quote).await, "QUOTE_NOT_FOUND");
        let mut wrong_claim = args.clone();
        wrong_claim["estimates"][0]["claim_ids"] = json!(["not-a-claim"]);
        tool_error(
            validate(&db, source, &wrong_claim).await,
            "INVALID_ESTIMATE",
        );
        let mut wrong_unit = args.clone();
        wrong_unit["estimates"][0]["quantity_unit"] = json!("kW");
        tool_error(validate(&db, source, &wrong_unit).await, "INVALID_ESTIMATE");
        let mut fabricated_calculation = args.clone();
        fabricated_calculation["cost_calculation"] = json!({"subtotals":[]});
        tool_error(
            validate(&db, source, &fabricated_calculation).await,
            "INVALID_ESTIMATE",
        );

        let extraction = Uuid::new_v4();
        let duplicate_extraction = Uuid::new_v4();
        for id in [extraction, duplicate_extraction] {
            sqlx::query("INSERT INTO agent_operations VALUES($1)")
                .bind(id)
                .execute(&db)
                .await
                .unwrap();
        }
        sqlx::query("INSERT INTO research_extractions(operation_id,source_operation_id,input,input_digest,reserved_input_tokens,reserved_output_tokens,reserved_tokens) VALUES($1,$2,$3,$4,100,200,300)")
            .bind(extraction).bind(source).bind(json!({"passage_ids":[passage_ids[0]]})).bind("b".repeat(64)).execute(&db).await.unwrap();
        let fake_origin = sqlx::query("INSERT INTO research_checkpoints(id,operation_id,content,digest,extraction_operation_id) VALUES($1,$2,'{}',$3,$4)")
            .bind(Uuid::new_v4()).bind(sources[2].0).bind("c".repeat(64)).bind(extraction).execute(&db).await.unwrap_err();
        database_code(fake_origin, "23503");
        sqlx::query("INSERT INTO research_checkpoints(id,operation_id,content,digest,extraction_operation_id) VALUES($1,$2,$3,$4,$5)")
            .bind(validated.id).bind(source).bind(&validated.content).bind(&validated.digest).bind(extraction).execute(&db).await.unwrap();
        let duplicate_checkpoint = sqlx::query("INSERT INTO research_checkpoints(id,operation_id,content,digest,extraction_operation_id) VALUES($1,$2,'{}',$3,$4)")
            .bind(Uuid::new_v4()).bind(source).bind("c".repeat(64)).bind(extraction).execute(&db).await.unwrap_err();
        database_code(duplicate_checkpoint, "23505");
        let duplicate_source = sqlx::query("INSERT INTO research_extractions(operation_id,source_operation_id,input,input_digest,reserved_input_tokens,reserved_output_tokens,reserved_tokens) VALUES($1,$2,'{}',$3,100,200,300)")
            .bind(duplicate_extraction).bind(source).bind("d".repeat(64)).execute(&db).await.unwrap_err();
        database_code(duplicate_source, "23505");
        let fake_same_operation = sqlx::query("INSERT INTO research_extractions(operation_id,source_operation_id,input,input_digest,reserved_input_tokens,reserved_output_tokens,reserved_tokens) VALUES($1,$1,'{}',$2,100,200,300)")
            .bind(sources[2].0).bind("d".repeat(64)).execute(&db).await.unwrap_err();
        database_code(fake_same_operation, "23514");
        let immutable =
            sqlx::query("UPDATE research_extractions SET input='{}' WHERE operation_id=$1")
                .bind(extraction)
                .execute(&db)
                .await
                .unwrap_err();
        database_code(immutable, "P0001");
        let immutable = sqlx::query("DELETE FROM research_extractions WHERE operation_id=$1")
            .bind(extraction)
            .execute(&db)
            .await
            .unwrap_err();
        database_code(immutable, "P0001");
        // The migration neither changes legacy checkpoint identity nor invents
        // a research slice for the independent extraction operation.
        sqlx::query("INSERT INTO research_checkpoints(id,operation_id,content,digest) VALUES($1,$2,'{}',$3)")
            .bind(Uuid::new_v4()).bind(source).bind("e".repeat(64)).execute(&db).await.unwrap();
        let fake_slice: i64 = sqlx::query_scalar(
            "SELECT count(*) FROM research_packet_operations WHERE operation_id=$1",
        )
        .bind(extraction)
        .fetch_one(&db)
        .await
        .unwrap();
        assert_eq!(fake_slice, 0);
    }

    #[tokio::test]
    #[ignore = "requires a disposable empty PostgreSQL DATABASE_URL"]
    async fn operation_budget_is_atomic_and_deduplicated() {
        let db = PgPoolOptions::new()
            .max_connections(16)
            .connect(&std::env::var("DATABASE_URL").unwrap())
            .await
            .unwrap();
        sqlx::raw_sql("CREATE TABLE runs(id uuid PRIMARY KEY,state jsonb NOT NULL); CREATE TABLE agent_operations(id uuid PRIMARY KEY,run_id uuid NOT NULL REFERENCES runs(id),session_id text,step_key text,agent_namespace text,agent_name text,status text,cancel_requested boolean NOT NULL DEFAULT false,instruction_revision bigint,started_at timestamptz); CREATE TABLE research_phase_receipts(run_id uuid,idempotency_key text,request jsonb); CREATE TABLE research_cancellations(run_id uuid PRIMARY KEY REFERENCES runs(id)); CREATE TABLE research_reviews(id uuid PRIMARY KEY); CREATE FUNCTION research_immutable() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'immutable'; END $$;").execute(&db).await.unwrap();
        sqlx::raw_sql(include_str!(
            "../../../migrations/0013_research_search_budget.sql"
        ))
        .execute(&db)
        .await
        .unwrap();
        sqlx::raw_sql(include_str!(
            "../../../migrations/0015_incremental_evidence.sql"
        ))
        .execute(&db)
        .await
        .unwrap();
        sqlx::raw_sql(include_str!(
            "../../../migrations/0016_adaptive_research.sql"
        ))
        .execute(&db)
        .await
        .unwrap();
        sqlx::raw_sql(include_str!(
            "../../../migrations/0018_evidence_extraction.sql"
        ))
        .execute(&db)
        .await
        .unwrap();
        let run = Uuid::new_v4();
        let op = Uuid::new_v4();
        let session = Uuid::new_v4().to_string();
        sqlx::query("INSERT INTO runs VALUES($1,$2)")
            .bind(run)
            .bind(json!({"status":"running","revision":1}))
            .execute(&db)
            .await
            .unwrap();
        sqlx::query("INSERT INTO agent_operations(id,run_id,session_id,agent_namespace,agent_name,status,cancel_requested,instruction_revision,started_at) VALUES($1,$2,$3,'kagent','investigator','running',false,1,now())").bind(op).bind(run).bind(&session).execute(&db).await.unwrap();
        sqlx::query(
            "INSERT INTO research_search_budgets(operation_id,run_id,search_limit) VALUES($1,$2,8)",
        )
        .bind(op)
        .bind(run)
        .execute(&db)
        .await
        .unwrap();
        let calls = Arc::new(AtomicUsize::new(0));
        let counter = calls.clone();
        let app = Router::new().route(
            "/mcp",
            post(move |Json(v): Json<Value>| {
                let counter = counter.clone();
                async move {
                    if v["method"] == "tools/call" {
                        counter.fetch_add(1, Ordering::SeqCst);
                    }
                    if v["method"] == "tools/call" && v["params"]["name"] == "find_in_document" {
                        let passage=json!({"passage_id":"pass_bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","document_id":"doc_1","source_url":"https://example.org/source","content_sha256":"b".repeat(64),"start":0,"end":6,"total_chars":6,"untrusted_source_text":"éclair"});
                        Json(json!({"jsonrpc":"2.0","id":v["id"],"result":{"isError":false,"content":[{"type":"text","text":json!({"matches":[passage],"status":"ok"}).to_string()}]}}))
                    } else if v["method"] == "tools/call" && v["params"]["name"] == "read_document" && v["params"]["arguments"]["document_id"] == "durable" {
                        let passage=json!({"passage_id":"pass_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","document_id":"doc_1","source_url":"https://example.org/source","content_sha256":"a".repeat(64),"start":0,"end":6,"total_chars":6,"untrusted_source_text":"éclair"});
                        Json(json!({"jsonrpc":"2.0","id":v["id"],"result":{"isError":false,"content":[{"type":"text","text":passage.to_string()}]}}))
                    } else if v["method"] == "tools/list" {
                        Json(json!({"jsonrpc":"2.0","id":v["id"],"result":{"tools":[{"name":"search_papers"},{"name":"trending_papers"},{"name":"calculate"}]}}))
                    } else { Json(json!({"jsonrpc":"2.0","id":v["id"],"result":{"isError":false}})) }
                }
            }),
        );
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = listener.local_addr().unwrap();
        let server = tokio::spawn(async move { axum::serve(listener, app).await.unwrap() });
        let gateway = test_gateway(db.clone(), format!("http://{address}/mcp"));
        assert_eq!(
            gateway
                .process(
                    &Uuid::new_v4().to_string(),
                    "uid",
                    None,
                    json!({"jsonrpc":"2.0","id":1,"method":"initialize"})
                )
                .await
                .unwrap_err(),
            StatusCode::FORBIDDEN
        );
        let (_, mcp) = gateway
            .process(
                &session,
                "uid",
                None,
                json!({"jsonrpc":"2.0","id":1,"method":"initialize"}),
            )
            .await
            .unwrap();
        let mcp = mcp.unwrap();
        let listed = gateway
            .process(
                &session,
                "uid",
                Some(mcp),
                json!({"jsonrpc":"2.0","id":9,"method":"tools/list"}),
            )
            .await
            .unwrap()
            .0
            .unwrap();
        assert_eq!(
            listed["result"]["tools"],
            json!([{"name":"search_papers"},{"name":"calculate"}])
        );
        assert_eq!(gateway.process(&session,"uid",Some(mcp),json!({"jsonrpc":"2.0","id":10,"method":"tools/call","params":{"name":"trending_papers","arguments":{}}})).await.unwrap_err(),StatusCode::FORBIDDEN);
        assert_eq!(
            gateway
                .process(
                    &session,
                    "other",
                    Some(mcp),
                    json!({"jsonrpc":"2.0","id":1,"method":"ping"})
                )
                .await
                .unwrap_err(),
            StatusCode::FORBIDDEN
        );
        let mut tasks = Vec::new();
        for i in 0..12 {
            let gateway = gateway.clone();
            let session = session.clone();
            tasks.push(tokio::spawn(async move { gateway.process(&session,"uid",Some(mcp),json!({"jsonrpc":"2.0","id":i,"method":"tools/call","params":{"name":"search_public_web","arguments":{"query":format!("q{i}")}}})).await.unwrap().0.unwrap() }));
        }
        let mut accepted = 0;
        let mut exhausted = 0;
        let mut accepted_request = None;
        for (i, task) in tasks.into_iter().enumerate() {
            let r = task.await.unwrap();
            if r["result"]["isError"] == false {
                accepted += 1;
                accepted_request = Some(i);
            } else {
                assert_eq!(
                    r["result"]["structuredContent"]["error"]["code"],
                    "SEARCH_BUDGET_EXHAUSTED"
                );
                exhausted += 1;
            }
        }
        assert_eq!(
            (accepted, exhausted, calls.load(Ordering::SeqCst)),
            (8, 4, 8)
        );
        let i = accepted_request.unwrap();
        let request = json!({"jsonrpc":"2.0","id":i,"method":"tools/call","params":{"name":"search_public_web","arguments":{"query":format!("q{i}")}}});
        assert_eq!(
            gateway
                .process(&session, "uid", Some(mcp), request.clone())
                .await
                .unwrap()
                .0
                .unwrap()["result"]["isError"],
            false
        );
        assert_eq!(calls.load(Ordering::SeqCst), 8);
        let mut changed = request;
        changed["params"]["arguments"]["query"] = json!("different");
        assert_eq!(
            gateway
                .process(&session, "uid", Some(mcp), changed)
                .await
                .unwrap_err(),
            StatusCode::CONFLICT
        );
        let read = json!({"jsonrpc":"2.0","id":100,"method":"tools/call","params":{"name":"read_document","arguments":{"document_id":"fixture"}}});
        assert_eq!(
            gateway
                .process(&session, "uid", Some(mcp), read)
                .await
                .unwrap()
                .0
                .unwrap()["result"]["isError"],
            false
        );
        let (_, next_mcp) = gateway
            .process(
                &session,
                "uid",
                None,
                json!({"jsonrpc":"2.0","id":1,"method":"initialize"}),
            )
            .await
            .unwrap();
        assert_ne!(mcp, next_mcp.unwrap());
        sqlx::query("UPDATE runs SET state=jsonb_set(state,'{revision}','2') WHERE id=$1")
            .bind(run)
            .execute(&db)
            .await
            .unwrap();
        assert_eq!(
            gateway
                .process(
                    &session,
                    "uid",
                    Some(mcp),
                    json!({"jsonrpc":"2.0","id":49,"method":"ping"})
                )
                .await
                .unwrap_err(),
            StatusCode::FORBIDDEN
        );
        sqlx::query("UPDATE runs SET state=jsonb_set(state,'{revision}','1') WHERE id=$1")
            .bind(run)
            .execute(&db)
            .await
            .unwrap();
        sqlx::query("UPDATE agent_operations SET cancel_requested=true WHERE id=$1")
            .bind(op)
            .execute(&db)
            .await
            .unwrap();
        assert_eq!(
            gateway
                .process(
                    &session,
                    "uid",
                    Some(mcp),
                    json!({"jsonrpc":"2.0","id":50,"method":"ping"})
                )
                .await
                .unwrap_err(),
            StatusCode::FORBIDDEN
        );
        let op2 = Uuid::new_v4();
        let session2 = Uuid::new_v4().to_string();
        sqlx::query("INSERT INTO agent_operations(id,run_id,session_id,agent_namespace,agent_name,status,instruction_revision,started_at) VALUES($1,$2,$3,'kagent','incremental','running',1,now())").bind(op2).bind(run).bind(&session2).execute(&db).await.unwrap();
        sqlx::query(
            "INSERT INTO research_search_budgets(operation_id,run_id,search_limit) VALUES($1,$2,8)",
        )
        .bind(op2)
        .bind(run)
        .execute(&db)
        .await
        .unwrap();
        sqlx::query("INSERT INTO research_packet_budgets(run_id,revision,cycle,packet_id,search_limit,turn_limit,token_limit) VALUES($1,1,1,'packet',2,24,1000000)").bind(run).execute(&db).await.unwrap();
        sqlx::query("INSERT INTO research_packet_operations(operation_id,run_id,revision,cycle,packet_id,slice) VALUES($1,$2,1,1,'packet',0)").bind(op2).bind(run).execute(&db).await.unwrap();
        let mcp2 = gateway
            .process(
                &session2,
                "uid2",
                None,
                json!({"jsonrpc":"2.0","id":1,"method":"initialize"}),
            )
            .await
            .unwrap()
            .1
            .unwrap();
        let read = json!({"jsonrpc":"2.0","id":200,"method":"tools/call","params":{"name":"read_document","arguments":{"document_id":"durable"}}});
        gateway
            .process(&session2, "uid2", Some(mcp2), read)
            .await
            .unwrap();
        let saved: Value = sqlx::query_scalar(
            "SELECT passage FROM research_passages WHERE operation_id=$1 AND passage_id='pass_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'",
        )
        .bind(op2)
        .fetch_one(&db)
        .await
        .unwrap();
        assert_eq!(saved["untrusted_source_text"], "éclair");
        let checkpoint = Uuid::new_v4();
        let call = json!({"jsonrpc":"2.0","id":201,"method":"tools/call","params":{"name":"research_checkpoint","arguments":{"checkpoint_id":checkpoint,"claims":[{"id":"claim-1","statement":"Observed","supports":[{"passage_id":"pass_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","quote":"écl"}]}]}}});
        let first = gateway
            .process(&session2, "uid2", Some(mcp2), call.clone())
            .await
            .unwrap()
            .0
            .unwrap();
        assert_eq!(first["result"]["isError"], false);
        let origin: Option<Uuid> = sqlx::query_scalar(
            "SELECT extraction_operation_id FROM research_checkpoints WHERE id=$1",
        )
        .bind(checkpoint)
        .fetch_one(&db)
        .await
        .unwrap();
        assert_eq!(origin, None);
        assert_eq!(
            gateway
                .process(&session2, "uid2", Some(mcp2), call.clone())
                .await
                .unwrap()
                .0
                .unwrap(),
            first
        );
        let mut changed = call;
        changed["params"]["arguments"]["claims"][0]["statement"] = json!("different");
        let changed = gateway
            .process(&session2, "uid2", Some(mcp2), changed)
            .await
            .unwrap()
            .0
            .unwrap();
        assert_eq!(
            changed["result"]["structuredContent"]["error"]["code"],
            "CHECKPOINT_ID_CONFLICT"
        );
        let unsupported = json!({"jsonrpc":"2.0","id":203,"method":"tools/call","params":{"name":"research_checkpoint","arguments":{"checkpoint_id":Uuid::new_v4(),"claims":[{"id":"bad","statement":"Fabricated","supports":[{"passage_id":"pass_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","quote":"not in source"}]}]}}});
        let unsupported = gateway
            .process(&session2, "uid2", Some(mcp2), unsupported)
            .await
            .unwrap()
            .0
            .unwrap();
        assert_eq!(
            unsupported["result"]["structuredContent"]["error"]["code"],
            "QUOTE_NOT_FOUND"
        );
        let estimate = json!({"id":"cost-1","component":"wiring","scenario":"upgrade","basis":"incremental","unit":"item","low_cents":100,"high_cents":200,"quantity":2,"geography":"test","as_of":"2026","inclusions":[],"exclusions":[],"assumptions":[],"claim_ids":["claim-1"]});
        let cost_checkpoint = Uuid::new_v4();
        let cost_call = json!({"jsonrpc":"2.0","id":204,"method":"tools/call","params":{"name":"research_checkpoint","arguments":{"checkpoint_id":cost_checkpoint,"claims":[{"id":"claim-1","statement":"Observed","supports":[{"passage_id":"pass_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","quote":"écl"}]}],"estimates":[estimate]}}});
        gateway
            .process(&session2, "uid2", Some(mcp2), cost_call.clone())
            .await
            .unwrap();
        let content: Value =
            sqlx::query_scalar("SELECT content FROM research_checkpoints WHERE id=$1")
                .bind(cost_checkpoint)
                .fetch_one(&db)
                .await
                .unwrap();
        assert_eq!(
            content["cost_calculation"]["estimates"][0]["total_low_cents"],
            200
        );
        let mut bad_cost = cost_call;
        bad_cost["params"]["arguments"]["checkpoint_id"] = json!(Uuid::new_v4());
        bad_cost["params"]["arguments"]["estimates"][0]["claim_ids"] = json!(["missing"]);
        let bad_cost = gateway
            .process(&session2, "uid2", Some(mcp2), bad_cost)
            .await
            .unwrap()
            .0
            .unwrap();
        assert_eq!(
            bad_cost["result"]["structuredContent"]["error"]["code"],
            "INVALID_ESTIMATE"
        );
        let turn = Uuid::new_v4();
        let reserve = json!({"jsonrpc":"2.0","id":202,"method":"tools/call","params":{"name":"research_budget","arguments":{"turn_id":turn,"input_token_bound":100,"output_token_bound":8192}}});
        let first = gateway
            .process(&session2, "uid2", Some(mcp2), reserve.clone())
            .await
            .unwrap()
            .0
            .unwrap();
        assert_eq!(first["result"]["structuredContent"]["allowed"], true);
        let replay = gateway
            .process(&session2, "uid2", Some(mcp2), reserve.clone())
            .await
            .unwrap()
            .0
            .unwrap();
        assert_eq!(replay["result"]["structuredContent"]["allowed"], true);
        assert!(
            replay["result"]["structuredContent"]["remaining_seconds"]
                .as_u64()
                .unwrap()
                <= first["result"]["structuredContent"]["remaining_seconds"]
                    .as_u64()
                    .unwrap()
        );
        let usage:(i32,i64)=sqlx::query_as("SELECT turns_used,tokens_reserved FROM research_packet_budgets WHERE run_id=$1 AND packet_id='packet'").bind(run).fetch_one(&db).await.unwrap();
        assert_eq!(usage, (1, 8292));
        sqlx::query(
            "UPDATE agent_operations SET started_at=now()-interval '601 seconds' WHERE id=$1",
        )
        .bind(op2)
        .execute(&db)
        .await
        .unwrap();
        let expired = gateway
            .process(&session2, "uid2", Some(mcp2), reserve)
            .await
            .unwrap()
            .0
            .unwrap();
        assert_eq!(
            expired["result"]["structuredContent"]["reason"],
            "slice_deadline"
        );
        assert_eq!(expired["result"]["structuredContent"]["allowed"], false);
        let expired_read=gateway.process(&session2,"uid2",Some(mcp2),json!({"jsonrpc":"2.0","id":205,"method":"tools/call","params":{"name":"read_document","arguments":{"document_id":"durable"}}})).await.unwrap().0.unwrap();
        assert_eq!(
            expired_read["result"]["structuredContent"]["error"]["code"],
            "SLICE_TIME_LIMIT"
        );
        sqlx::query("UPDATE agent_operations SET started_at=now() WHERE id=$1")
            .bind(op2)
            .execute(&db)
            .await
            .unwrap();
        for i in 0..3 {
            let result=gateway.process(&session2,"uid2",Some(mcp2),json!({"jsonrpc":"2.0","id":300+i,"method":"tools/call","params":{"name":"search_public_web","arguments":{"query":format!("incremental {i}")}}})).await.unwrap().0.unwrap();
            assert_eq!(result["result"]["isError"], i == 2);
        }
        sqlx::query("UPDATE agent_operations SET status='completed' WHERE id=$1")
            .bind(op2)
            .execute(&db)
            .await
            .unwrap();
        let op3 = Uuid::new_v4();
        let session3 = Uuid::new_v4().to_string();
        sqlx::query("INSERT INTO agent_operations(id,run_id,session_id,agent_namespace,agent_name,status,instruction_revision,started_at) VALUES($1,$2,$3,'kagent','incremental','running',1,now())").bind(op3).bind(run).bind(&session3).execute(&db).await.unwrap();
        sqlx::query(
            "INSERT INTO research_search_budgets(operation_id,run_id,search_limit) VALUES($1,$2,8)",
        )
        .bind(op3)
        .bind(run)
        .execute(&db)
        .await
        .unwrap();
        sqlx::query("INSERT INTO research_packet_operations(operation_id,run_id,revision,cycle,packet_id,slice) VALUES($1,$2,1,1,'packet',1)").bind(op3).bind(run).execute(&db).await.unwrap();
        let mcp3 = gateway
            .process(
                &session3,
                "uid3",
                None,
                json!({"jsonrpc":"2.0","id":1,"method":"initialize"}),
            )
            .await
            .unwrap()
            .1
            .unwrap();
        let exhausted=gateway.process(&session3,"uid3",Some(mcp3),json!({"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"search_papers","arguments":{"query":"another"}}})).await.unwrap().0.unwrap();
        assert_eq!(
            exhausted["result"]["structuredContent"]["error"]["code"],
            "SEARCH_BUDGET_EXHAUSTED"
        );
        let used:(i32,i32)=sqlx::query_as("SELECT b.searches_used,o.used FROM research_packet_budgets b JOIN research_search_budgets o ON o.operation_id=$2 WHERE b.run_id=$1 AND b.packet_id='packet'").bind(run).bind(op3).fetch_one(&db).await.unwrap();
        assert_eq!(used, (2, 0));
        sqlx::query(
            "UPDATE research_packet_operations SET tool_admissions=48 WHERE operation_id=$1",
        )
        .bind(op3)
        .execute(&db)
        .await
        .unwrap();
        let limit=gateway.process(&session3,"uid3",Some(mcp3),json!({"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"calculate","arguments":{"expression":"2+2"}}})).await.unwrap().0.unwrap();
        assert_eq!(
            limit["result"]["structuredContent"]["error"]["code"],
            "TOOL_ADMISSION_EXHAUSTED"
        );
        let progress=gateway.process(&session3,"uid3",Some(mcp3),json!({"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"research_progress","arguments":{}}})).await.unwrap().0.unwrap();
        assert_eq!(
            progress["result"]["structuredContent"]["tool_admissions"],
            48
        );
        let op4 = Uuid::new_v4();
        let session4 = Uuid::new_v4().to_string();
        sqlx::query("INSERT INTO agent_operations(id,run_id,session_id,agent_namespace,agent_name,status,instruction_revision,started_at) VALUES($1,$2,$3,'kagent','incremental','running',1,now())").bind(op4).bind(run).bind(&session4).execute(&db).await.unwrap();
        sqlx::query(
            "INSERT INTO research_search_budgets(operation_id,run_id,search_limit) VALUES($1,$2,8)",
        )
        .bind(op4)
        .bind(run)
        .execute(&db)
        .await
        .unwrap();
        sqlx::query("INSERT INTO research_packet_budgets(run_id,revision,cycle,packet_id,search_limit,turn_limit,token_limit) VALUES($1,1,1,'repeat',8,48,1000000)").bind(run).execute(&db).await.unwrap();
        sqlx::query("INSERT INTO research_packet_operations(operation_id,run_id,revision,cycle,packet_id,slice) VALUES($1,$2,1,1,'repeat',0)").bind(op4).bind(run).execute(&db).await.unwrap();
        sqlx::query("UPDATE agent_operations SET step_key='phase-'||encode(sha256(convert_to('adaptive-test','UTF8')),'hex') WHERE id=$1").bind(op4).execute(&db).await.unwrap();
        sqlx::query("INSERT INTO research_phase_receipts(run_id,idempotency_key,request) VALUES($1,'adaptive-test',$2)").bind(run).bind(json!({"phase":"research","adaptive_research":true})).execute(&db).await.unwrap();
        let mcp4 = gateway
            .process(
                &session4,
                "uid4",
                None,
                json!({"jsonrpc":"2.0","id":1,"method":"initialize"}),
            )
            .await
            .unwrap()
            .1
            .unwrap();
        let adaptive_turn = Uuid::new_v4();
        let reserve = json!({"jsonrpc":"2.0","id":390,"method":"tools/call","params":{"name":"research_budget","arguments":{"turn_id":adaptive_turn,"input_token_bound":100,"output_token_bound":8192}}});
        let reservation = gateway
            .process(&session4, "uid4", Some(mcp4), reserve)
            .await
            .unwrap()
            .0
            .unwrap();
        assert_eq!(
            reservation["result"]["structuredContent"]["slice_turns_remaining"],
            15
        );
        let settle = json!({"jsonrpc":"2.0","id":391,"method":"tools/call","params":{"name":"research_budget","arguments":{"action":"settle","turn_id":adaptive_turn,"prompt_tokens":20,"output_tokens":30,"total_tokens":50}}});
        let result = gateway
            .process(&session4, "uid4", Some(mcp4), settle.clone())
            .await
            .unwrap()
            .0
            .unwrap();
        assert_eq!(result["result"]["structuredContent"]["settled"], true);
        gateway
            .process(&session4, "uid4", Some(mcp4), settle.clone())
            .await
            .unwrap();
        let mut conflict = settle;
        conflict["params"]["arguments"]["output_tokens"] = json!(31);
        conflict["params"]["arguments"]["total_tokens"] = json!(51);
        assert_eq!(
            gateway
                .process(&session4, "uid4", Some(mcp4), conflict)
                .await
                .unwrap_err(),
            StatusCode::CONFLICT
        );
        let charged:(i64,i64)=sqlx::query_as("SELECT tokens_reserved,tokens_actual FROM research_packet_budgets WHERE run_id=$1 AND packet_id='repeat'").bind(run).fetch_one(&db).await.unwrap();
        assert_eq!(charged, (50, 50));
        for n in 2..=16 {
            let result=gateway.process(&session4,"uid4",Some(mcp4),json!({"jsonrpc":"2.0","id":500+n,"method":"tools/call","params":{"name":"research_budget","arguments":{"turn_id":Uuid::new_v4(),"input_token_bound":100,"output_token_bound":8192}}})).await.unwrap().0.unwrap();
            assert_eq!(result["result"]["structuredContent"]["allowed"], true);
            assert_eq!(result["result"]["structuredContent"]["closing"], n >= 10);
            assert_eq!(result["result"]["structuredContent"]["finalizing"], n >= 14);
        }
        let denied=gateway.process(&session4,"uid4",Some(mcp4),json!({"jsonrpc":"2.0","id":600,"method":"tools/call","params":{"name":"research_budget","arguments":{"turn_id":Uuid::new_v4(),"input_token_bound":100,"output_token_bound":8192}}})).await.unwrap().0.unwrap();
        assert_eq!(
            denied["result"]["structuredContent"]["reason"],
            "slice_turn_limit"
        );
        let outstanding:(i64,i64)=sqlx::query_as("SELECT tokens_reserved,tokens_actual FROM research_packet_budgets WHERE run_id=$1 AND packet_id='repeat'").bind(run).fetch_one(&db).await.unwrap();
        assert_eq!(outstanding, (50 + 15 * 8292, 50));
        let missing = json!({"jsonrpc":"2.0","id":396,"method":"tools/call","params":{"name":"research_budget","arguments":{"action":"settle","turn_id":Uuid::new_v4(),"prompt_tokens":20,"output_tokens":30,"total_tokens":50}}});
        assert_eq!(
            gateway
                .process(&session4, "uid4", Some(mcp4), missing)
                .await
                .unwrap_err(),
            StatusCode::BAD_REQUEST
        );
        gateway.process(&session4,"uid4",Some(mcp4),json!({"jsonrpc":"2.0","id":392,"method":"tools/call","params":{"name":"find_in_document","arguments":{"document_id":"fixture","query":"cl"}}})).await.unwrap();
        let passage_count: i64 =
            sqlx::query_scalar("SELECT count(*) FROM research_passages WHERE operation_id=$1")
                .bind(op4)
                .fetch_one(&db)
                .await
                .unwrap();
        assert_eq!(passage_count, 1);
        let find_checkpoint = json!({"jsonrpc":"2.0","id":393,"method":"tools/call","params":{"name":"research_checkpoint","arguments":{"checkpoint_id":Uuid::new_v4(),"claims":[{"id":"claim","statement":"Observed","supports":[{"passage_id":"pass_bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","quote":"écl"}]}]}}});
        let result = gateway
            .process(&session4, "uid4", Some(mcp4), find_checkpoint)
            .await
            .unwrap()
            .0
            .unwrap();
        assert_eq!(result["result"]["isError"], false);
        let empty=gateway.process(&session4,"uid4",Some(mcp4),json!({"jsonrpc":"2.0","id":394,"method":"tools/call","params":{"name":"research_checkpoint","arguments":{"checkpoint_id":Uuid::new_v4(),"claims":[]}}})).await.unwrap().0.unwrap();
        assert_eq!(
            empty["result"]["structuredContent"]["error"]["code"],
            "EMPTY_CLAIMS"
        );
        let bad_id=gateway.process(&session4,"uid4",Some(mcp4),json!({"jsonrpc":"2.0","id":395,"method":"tools/call","params":{"name":"research_checkpoint","arguments":{"checkpoint_id":Uuid::new_v4(),"claims":[{"id":"c","statement":"Observed","supports":[{"passage_id":"doc_wrong","quote":"écl"}]}]}}})).await.unwrap().0.unwrap();
        assert_eq!(
            bad_id["result"]["structuredContent"]["error"]["code"],
            "INVALID_PASSAGE_ID"
        );
        for i in 0..3 {
            let result=gateway.process(&session4,"uid4",Some(mcp4),json!({"jsonrpc":"2.0","id":400+i,"method":"tools/call","params":{"name":"search_public_web","arguments":{"query":"same"}}})).await.unwrap().0.unwrap();
            assert_eq!(result["result"]["isError"], false);
        }
        let progress=gateway.process(&session4,"uid4",Some(mcp4),json!({"jsonrpc":"2.0","id":404,"method":"tools/call","params":{"name":"research_progress","arguments":{}}})).await.unwrap().0.unwrap();
        assert_eq!(
            progress["result"]["structuredContent"]["reason"],
            "repeated_search_without_new_passage"
        );
        let replay=gateway.process(&session4,"uid4",Some(mcp4),json!({"jsonrpc":"2.0","id":400,"method":"tools/call","params":{"name":"search_public_web","arguments":{"query":"same"}}})).await.unwrap().0.unwrap();
        assert_eq!(replay["result"]["isError"], false);
        let stopped=gateway.process(&session4,"uid4",Some(mcp4),json!({"jsonrpc":"2.0","id":405,"method":"tools/call","params":{"name":"search_public_web","arguments":{"query":"different"}}})).await.unwrap().0.unwrap();
        assert_eq!(
            stopped["result"]["structuredContent"]["error"]["code"],
            "RESEARCH_NO_PROGRESS"
        );
        server.abort();
    }
}
