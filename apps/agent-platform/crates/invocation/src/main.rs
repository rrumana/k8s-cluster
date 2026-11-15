use agent_invocation::Gateway;
use std::{collections::HashMap, sync::Arc, time::Duration};
fn required(name: &str) -> Result<String, Box<dyn std::error::Error>> {
    let value = std::env::var(name)?;
    if value.is_empty() {
        return Err(format!("{name} is required").into());
    }
    Ok(value)
}
#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    let _ = rustls::crypto::ring::default_provider().install_default();
    let roles: HashMap<String, Vec<String>> = serde_json::from_str(&required("INVOCATION_ROLES")?)?;
    if roles.is_empty()
        || roles.iter().any(|(subject, agents)| {
            !subject.starts_with("system:serviceaccount:agent-platform:")
                || agents.is_empty()
                || agents.iter().any(|a| !a.starts_with("kagent/"))
        })
    {
        return Err("invalid invocation role policy".into());
    }
    let upstream_url = required("KAGENT_CONTROLLER_URL")?;
    let parsed = reqwest::Url::parse(&upstream_url)?;
    if parsed.scheme() != "http"
        || parsed.host_str() != Some("kagent-controller.kagent.svc.cluster.local")
        || parsed.port() != Some(8083)
        || parsed.path() != "/"
        || parsed.query().is_some()
        || parsed.fragment().is_some()
        || !parsed.username().is_empty()
        || parsed.password().is_some()
    {
        return Err("controller URL must be the private, policy-restricted endpoint".into());
    }
    let kube_ca = std::fs::read("/var/run/secrets/kubernetes.io/serviceaccount/ca.crt")?;
    let kube = reqwest::Client::builder()
        .timeout(Duration::from_secs(10))
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .add_root_certificate(reqwest::Certificate::from_pem(&kube_ca)?)
        .build()?;
    let app = Gateway {
        kube,
        upstream: agent_invocation::client(Duration::from_secs(120))?,
        review_url: "https://kubernetes.default.svc/apis/authentication.k8s.io/v1/tokenreviews"
            .into(),
        upstream_url: upstream_url.trim_end_matches('/').into(),
        reviewer_token: "/var/run/secrets/kubernetes.io/serviceaccount/token".into(),
        roles: Arc::new(roles),
    }
    .router();
    let cert_path = required("TLS_CERT_PATH")?;
    let key_path = required("TLS_KEY_PATH")?;
    let tls = axum_server::tls_rustls::RustlsConfig::from_pem_file(&cert_path, &key_path).await?;
    let renewal = tls.clone();
    tokio::spawn(async move {
        loop {
            tokio::time::sleep(Duration::from_secs(300)).await;
            if renewal
                .reload_from_pem_file(&cert_path, &key_path)
                .await
                .is_err()
            {
                eprintln!("TLS certificate reload failed; retaining previous configuration");
            }
        }
    });
    axum_server::bind_rustls("0.0.0.0:8443".parse()?, tls)
        .serve(app.into_make_service())
        .await?;
    Ok(())
}
