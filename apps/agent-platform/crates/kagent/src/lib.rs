//! Unary gRPC-Web adapter for the pinned Kagent controller, not an inference proxy.
//! IDs come from the durable operation ledger. No method retries automatically.
use futures_util::StreamExt;
use prost::Message as ProtoMessage;
use reqwest::{Certificate, Url, header};
use serde::{Deserialize, Serialize};
use std::{path::PathBuf, time::Duration};

pub mod session {
    include!(concat!(env!("OUT_DIR"), "/kagent.api.v1.rs"));
}
pub mod a2a {
    include!(concat!(env!("OUT_DIR"), "/lf.a2a.v1.rs"));
}

pub const UPSTREAM_REVISION: &str = "a08cde76ad6482dd758a4220b14213d79185ac30";
pub const TOKEN_AUDIENCE: &str = "kagent-invocation";
const SESSION_SERVICE: &str = "kagent.api.v1.SessionService";
const A2A_SERVICE: &str = "lf.a2a.v1.A2AService";
pub const MAX_AGENT_MESSAGE_BYTES: usize = 7 * 1024 * 1024;
const MAX_REQUEST_BYTES: usize = 8 * 1024 * 1024;
const MAX_RESPONSE_BYTES: usize = 4 * 1024 * 1024;

pub struct Config {
    /// The controller API origin, typically https://kagent-controller.kagent.svc:8083.
    pub endpoint: String,
    /// Projected ServiceAccount token with audience kagent-invocation.
    pub token_path: PathBuf,
    pub ca_cert_path: Option<PathBuf>,
    pub request_timeout: Duration,
}

#[derive(Clone)]
pub struct Client {
    http: reqwest::Client,
    endpoint: Url,
    token_path: PathBuf,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub enum Failure {
    Timeout,
    Transport,
    Http(u16),
    Grpc(u32),
    InvalidResponse,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub enum Outcome<T> {
    Acknowledged(T),
    /// Dispatch may have occurred. Reconcile the persisted session/message IDs;
    /// never turn this into an unconditional SendMessage retry.
    Uncertain(Failure),
    Rejected(Failure),
}

#[derive(Debug, thiserror::Error)]
pub enum Error {
    #[error("invalid Kagent adapter configuration")]
    Configuration,
    #[error("invalid Kagent request: {0}")]
    InvalidRequest(&'static str),
    #[error("unable to read projected Kagent token")]
    Token,
    #[error("unable to read controller CA certificate")]
    Certificate,
    #[error("read-only Kagent observation failed: {0:?}")]
    Observation(Failure),
}

impl Client {
    pub fn new(config: Config) -> Result<Self, Error> {
        let endpoint = Url::parse(&config.endpoint).map_err(|_| Error::Configuration)?;
        let local = matches!(
            endpoint.host_str(),
            Some("127.0.0.1" | "localhost" | "[::1]")
        );
        if (endpoint.scheme() != "https" && !(endpoint.scheme() == "http" && local))
            || endpoint.path() != "/"
            || endpoint.query().is_some()
            || endpoint.fragment().is_some()
            || !endpoint.username().is_empty()
            || endpoint.password().is_some()
            || config.request_timeout.is_zero()
        {
            return Err(Error::Configuration);
        }
        let mut builder = reqwest::Client::builder()
            // gRPC-Web needs no HTTP/2 replay behavior; every mutation is one POST.
            .http1_only()
            .timeout(config.request_timeout)
            .connect_timeout(config.request_timeout.min(Duration::from_secs(10)))
            .redirect(reqwest::redirect::Policy::none())
            .no_proxy();
        if let Some(path) = config.ca_cert_path {
            let pem = std::fs::read(path).map_err(|_| Error::Certificate)?;
            let cert = Certificate::from_pem(&pem).map_err(|_| Error::Certificate)?;
            builder = builder.add_root_certificate(cert);
        }
        let http = builder.build().map_err(|_| Error::Configuration)?;
        Ok(Self {
            http,
            endpoint,
            token_path: config.token_path,
        })
    }

    /// Retry only with the SAME immutable request_id, Agent and name. Kagent's
    /// SessionService explicitly guarantees that lifecycle retry contract.
    pub async fn create_session(
        &self,
        agent: session::ResourceReference,
        request_id: &str,
        name: &str,
    ) -> Result<Outcome<session::Session>, Error> {
        validate_agent(&agent)?;
        nonempty_id(request_id)?;
        if request_id.len() > 128 || name.chars().count() > 200 {
            return Err(Error::InvalidRequest(
                "session request exceeds upstream limits",
            ));
        }
        let request = session::CreateSessionRequest {
            request_id: request_id.into(),
            name: name.into(),
            agent: Some(agent.clone()),
        };
        let result: Outcome<session::CreateSessionResponse> = self
            .rpc(SESSION_SERVICE, "CreateSession", &request, true)
            .await?;
        Ok(match result {
            Outcome::Acknowledged(response) => match response.session {
                Some(value) if valid_session(&value, &agent) => Outcome::Acknowledged(value),
                _ => Outcome::Uncertain(Failure::InvalidResponse),
            },
            Outcome::Uncertain(reason) => Outcome::Uncertain(reason),
            Outcome::Rejected(reason) => Outcome::Rejected(reason),
        })
    }

    pub async fn get_session(&self, session_id: &str) -> Result<Outcome<session::Session>, Error> {
        nonempty_id(session_id)?;
        let result: Outcome<session::GetSessionResponse> = self
            .rpc(
                SESSION_SERVICE,
                "GetSession",
                &session::GetSessionRequest {
                    session_id: session_id.into(),
                },
                false,
            )
            .await?;
        Ok(match result {
            Outcome::Acknowledged(response) => match response.session {
                Some(value) if value.id == session_id && value.context_id == session_id => {
                    Outcome::Acknowledged(value)
                }
                _ => return Err(Error::Observation(Failure::InvalidResponse)),
            },
            Outcome::Uncertain(reason) => Outcome::Uncertain(reason),
            Outcome::Rejected(reason) => Outcome::Rejected(reason),
        })
    }

    /// Non-forced deletion closes admission and waits for upstream quiescence.
    /// Only a matching DELETED response confirms that late dispatch is fenced.
    pub async fn delete_session(
        &self,
        session_id: &str,
    ) -> Result<Outcome<session::Session>, Error> {
        nonempty_id(session_id)?;
        let result: Outcome<session::DeleteSessionResponse> = self
            .rpc(
                SESSION_SERVICE,
                "DeleteSession",
                &session::DeleteSessionRequest {
                    session_id: session_id.into(),
                    force: false,
                },
                true,
            )
            .await?;
        Ok(match result {
            Outcome::Acknowledged(response) => match response.session {
                Some(value) if value.id == session_id && value.state == 6 => {
                    Outcome::Acknowledged(value)
                }
                _ => Outcome::Uncertain(Failure::InvalidResponse),
            },
            Outcome::Uncertain(reason) => Outcome::Uncertain(reason),
            Outcome::Rejected(reason) => Outcome::Rejected(reason),
        })
    }

    /// Sends in an explicitly created, isolated Session. Persist message_id and
    /// immutable payload BEFORE calling. An ambiguous result is never retried.
    pub async fn send_message(
        &self,
        agent: &session::ResourceReference,
        session_id: &str,
        message_id: &str,
        text: &str,
    ) -> Result<Outcome<a2a::SendMessageResponse>, Error> {
        validate_agent(agent)?;
        nonempty_id(session_id)?;
        nonempty_id(message_id)?;
        if text.is_empty() || text.len() > MAX_AGENT_MESSAGE_BYTES {
            return Err(Error::InvalidRequest(
                "message text exceeds the bounded agent request limit",
            ));
        }
        let request = a2a::SendMessageRequest {
            tenant: tenant(agent),
            message: Some(a2a::Message {
                message_id: message_id.into(),
                context_id: session_id.into(),
                role: 1,
                parts: vec![a2a::Part {
                    content: Some(a2a::part::Content::Text(text.into())),
                    ..Default::default()
                }],
                ..Default::default()
            }),
            configuration: Some(a2a::SendMessageConfiguration {
                return_immediately: true,
                history_length: Some(1),
            }),
        };
        if request.encoded_len().saturating_add(5) > MAX_REQUEST_BYTES {
            return Err(Error::InvalidRequest(
                "serialized agent request exceeds the wire limit",
            ));
        }
        let result: Outcome<a2a::SendMessageResponse> =
            self.rpc(A2A_SERVICE, "SendMessage", &request, true).await?;
        Ok(match result {
            Outcome::Acknowledged(value) => {
                let valid = match &value.payload {
                    Some(a2a::send_message_response::Payload::Task(t)) => valid_task(t, session_id),
                    Some(a2a::send_message_response::Payload::Message(m)) => {
                        !m.message_id.is_empty() && m.context_id == session_id
                    }
                    None => false,
                };
                if valid {
                    Outcome::Acknowledged(value)
                } else {
                    Outcome::Uncertain(Failure::InvalidResponse)
                }
            }
            other => other,
        })
    }

    /// One page, always filtered to the isolated session. Follow next_page_token
    /// before concluding a durable message_id is absent from task history.
    pub async fn list_tasks(
        &self,
        agent: &session::ResourceReference,
        session_id: &str,
        page_token: &str,
    ) -> Result<Outcome<a2a::ListTasksResponse>, Error> {
        validate_agent(agent)?;
        nonempty_id(session_id)?;
        let result: Outcome<a2a::ListTasksResponse> = self
            .rpc(
                A2A_SERVICE,
                "ListTasks",
                &a2a::ListTasksRequest {
                    tenant: tenant(agent),
                    context_id: session_id.into(),
                    page_size: Some(100),
                    page_token: page_token.into(),
                    include_artifacts: Some(true),
                    ..Default::default()
                },
                false,
            )
            .await?;
        if let Outcome::Acknowledged(response) = &result
            && response
                .tasks
                .iter()
                .any(|task| !valid_task(task, session_id))
        {
            return Err(Error::Observation(Failure::InvalidResponse));
        }
        Ok(result)
    }

    pub async fn get_task(
        &self,
        agent: &session::ResourceReference,
        session_id: &str,
        task_id: &str,
    ) -> Result<Outcome<a2a::Task>, Error> {
        validate_agent(agent)?;
        nonempty_id(session_id)?;
        nonempty_id(task_id)?;
        let result = self
            .rpc(
                A2A_SERVICE,
                "GetTask",
                &a2a::GetTaskRequest {
                    tenant: tenant(agent),
                    id: task_id.into(),
                    history_length: None,
                },
                false,
            )
            .await?;
        check_task_result(result, session_id, task_id, false)
    }

    pub async fn cancel_task(
        &self,
        agent: &session::ResourceReference,
        session_id: &str,
        task_id: &str,
    ) -> Result<Outcome<a2a::Task>, Error> {
        validate_agent(agent)?;
        nonempty_id(session_id)?;
        nonempty_id(task_id)?;
        let result = self
            .rpc(
                A2A_SERVICE,
                "CancelTask",
                &a2a::CancelTaskRequest {
                    tenant: tenant(agent),
                    id: task_id.into(),
                },
                true,
            )
            .await?;
        check_task_result(result, session_id, task_id, true)
    }

    async fn rpc<Req: ProtoMessage, Resp: ProtoMessage + Default>(
        &self,
        service: &str,
        method: &str,
        request: &Req,
        mutation: bool,
    ) -> Result<Outcome<Resp>, Error> {
        // Kubernetes rotates the symlink atomically; reopening per RPC observes
        // replacement tokens without retaining an expired token in the client.
        let token = tokio::fs::read_to_string(&self.token_path)
            .await
            .map_err(|_| Error::Token)?;
        let mut authorization = header::HeaderValue::from_str(&format!("Bearer {}", token.trim()))
            .map_err(|_| Error::Token)?;
        if token.trim().is_empty() {
            return Err(Error::Token);
        }
        authorization.set_sensitive(true);
        let url = self
            .endpoint
            .join(&format!("/{service}/{method}"))
            .map_err(|_| Error::Configuration)?;
        let body = encode_frame(0, &request.encode_to_vec());
        let response = self
            .http
            .post(url)
            .header(header::AUTHORIZATION, authorization)
            .header(header::CONTENT_TYPE, "application/grpc-web+proto")
            .header("x-grpc-web", "1")
            .header("a2a-version", "1.0")
            .body(body)
            .send()
            .await;
        let response = match response {
            Ok(response) => response,
            Err(error) => {
                return failed(
                    mutation,
                    if error.is_timeout() {
                        Failure::Timeout
                    } else {
                        Failure::Transport
                    },
                );
            }
        };
        let status = response.status();
        if !status.is_success() {
            let reason = Failure::Http(status.as_u16());
            if matches!(status.as_u16(), 400 | 401 | 403 | 404 | 405 | 415) {
                return Ok(Outcome::Rejected(reason));
            }
            return failed(mutation, reason);
        }
        if !response
            .headers()
            .get(header::CONTENT_TYPE)
            .and_then(|value| value.to_str().ok())
            .is_some_and(|value| value.split(';').next() == Some("application/grpc-web+proto"))
        {
            return failed(mutation, Failure::InvalidResponse);
        }
        let mut body = Vec::new();
        let mut stream = response.bytes_stream();
        while let Some(chunk) = stream.next().await {
            let chunk = match chunk {
                Ok(chunk) => chunk,
                Err(error) => {
                    return failed(
                        mutation,
                        if error.is_timeout() {
                            Failure::Timeout
                        } else {
                            Failure::Transport
                        },
                    );
                }
            };
            if body.len() + chunk.len() > MAX_RESPONSE_BYTES {
                return failed(mutation, Failure::InvalidResponse);
            }
            body.extend_from_slice(&chunk);
        }
        match decode_unary::<Resp>(&body) {
            Ok(value) => Ok(Outcome::Acknowledged(value)),
            Err(Failure::Grpc(code @ (3 | 5 | 6 | 7 | 12 | 16))) => {
                Ok(Outcome::Rejected(Failure::Grpc(code)))
            }
            Err(reason) => failed(mutation, reason),
        }
    }
}

fn failed<T>(mutation: bool, reason: Failure) -> Result<Outcome<T>, Error> {
    if mutation {
        Ok(Outcome::Uncertain(reason))
    } else {
        Err(Error::Observation(reason))
    }
}
fn tenant(agent: &session::ResourceReference) -> String {
    format!("{}/{}", agent.namespace, agent.name)
}
fn nonempty_id(id: &str) -> Result<(), Error> {
    if id.is_empty() || id.len() > 128 || id.chars().any(char::is_control) {
        Err(Error::InvalidRequest(
            "nonempty durable ID of at most 128 bytes required",
        ))
    } else {
        Ok(())
    }
}
fn validate_agent(agent: &session::ResourceReference) -> Result<(), Error> {
    let valid_label = |value: &str| {
        !value.is_empty()
            && value.len() <= 63
            && value
                .bytes()
                .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == b'-')
            && value
                .as_bytes()
                .first()
                .is_some_and(u8::is_ascii_alphanumeric)
            && value
                .as_bytes()
                .last()
                .is_some_and(u8::is_ascii_alphanumeric)
    };
    if !valid_label(&agent.namespace)
        || agent.name.len() > 253
        || !agent.name.split('.').all(valid_label)
    {
        Err(Error::InvalidRequest(
            "Agent must use a Kubernetes namespace/name",
        ))
    } else {
        Ok(())
    }
}
fn valid_session(value: &session::Session, agent: &session::ResourceReference) -> bool {
    !value.id.is_empty()
        && value.context_id == value.id
        && value.agent.as_ref().and_then(|p| p.r#ref.as_ref()) == Some(agent)
}
fn valid_task(task: &a2a::Task, session_id: &str) -> bool {
    !task.id.is_empty() && task.context_id == session_id
}
fn check_task_result(
    result: Outcome<a2a::Task>,
    session_id: &str,
    task_id: &str,
    mutation: bool,
) -> Result<Outcome<a2a::Task>, Error> {
    if let Outcome::Acknowledged(task) = &result
        && (!valid_task(task, session_id) || task.id != task_id)
    {
        return failed(mutation, Failure::InvalidResponse);
    }
    Ok(result)
}
fn encode_frame(flag: u8, data: &[u8]) -> Vec<u8> {
    let mut frame = Vec::with_capacity(5 + data.len());
    frame.push(flag);
    frame.extend_from_slice(&(data.len() as u32).to_be_bytes());
    frame.extend_from_slice(data);
    frame
}
fn decode_unary<T: ProtoMessage + Default>(body: &[u8]) -> Result<T, Failure> {
    let mut remaining = body;
    let mut message = None;
    let mut status = None;
    while !remaining.is_empty() {
        if remaining.len() < 5 {
            return Err(Failure::InvalidResponse);
        }
        let flag = remaining[0];
        let len = u32::from_be_bytes(remaining[1..5].try_into().unwrap()) as usize;
        if remaining.len() < 5 + len {
            return Err(Failure::InvalidResponse);
        }
        let data = &remaining[5..5 + len];
        if status.is_some() {
            return Err(Failure::InvalidResponse);
        }
        match flag {
            0 if message.is_none() => {
                message = Some(T::decode(data).map_err(|_| Failure::InvalidResponse)?)
            }
            128 => {
                let trailers = std::str::from_utf8(data).map_err(|_| Failure::InvalidResponse)?;
                for line in trailers.split("\r\n").filter(|line| !line.is_empty()) {
                    let (key, value) = line.split_once(':').ok_or(Failure::InvalidResponse)?;
                    if key.eq_ignore_ascii_case("grpc-status") {
                        if status.is_some() {
                            return Err(Failure::InvalidResponse);
                        }
                        status = Some(
                            value
                                .trim()
                                .parse::<u32>()
                                .map_err(|_| Failure::InvalidResponse)?,
                        );
                    }
                }
                if status.is_none() {
                    return Err(Failure::InvalidResponse);
                }
            }
            _ => return Err(Failure::InvalidResponse),
        }
        remaining = &remaining[5 + len..];
    }
    match status {
        Some(0) => message.ok_or(Failure::InvalidResponse),
        Some(code) => Err(Failure::Grpc(code)),
        None => Err(Failure::InvalidResponse),
    }
}

#[cfg(test)]
mod tests;
