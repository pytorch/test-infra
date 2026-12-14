//! Various utilities for interacting with the external world.
use anyhow::{Context, Result};
use aws_config::BehaviorVersion;
use aws_sdk_dynamodb as dynamodb;
use aws_sdk_s3 as s3;
use aws_sdk_s3::primitives::ByteStream;
use bytes::buf::Buf;
use bytes::Bytes;
use dynamodb::operation::update_item::UpdateItemError;
use flate2::read::GzDecoder;
use serde_dynamo::aws_sdk_dynamodb_1::to_attribute_value;
use std::io::Read;
use tracing::info;

use crate::rule_match::SerializedMatch;

static BUCKET_NAME: &str = "ossci-raw-job-status";

/// Creates an S3 client instance preconfigured with the right credentials/region.
pub async fn get_s3_client() -> s3::Client {
    let config = aws_config::defaults(BehaviorVersion::v2024_03_28())
        .region("us-east-1")
        .load()
        .await;
    s3::Client::new(&config)
}

pub async fn get_dynamo_client() -> dynamodb::Client {
    let config = aws_config::load_defaults(BehaviorVersion::v2024_03_28()).await;
    dynamodb::Client::new(&config)
}

/// Download a log for `job_id` from S3.
pub async fn download_log(
    client: &s3::Client,
    repo: &str,
    job_id: usize,
    is_temp_log: bool,
) -> Result<String> {
    let mut key = match repo {
        "pytorch/pytorch" => format!("log/{}", job_id),
        _ => format!("log/{}/{}", repo, job_id),
    };
    let mut bucket = BUCKET_NAME;
    if is_temp_log {
        key = format!("temp_logs/{}", job_id);
        bucket = "gha-artifacts";
    }
    let resp = client.get_object().bucket(bucket).key(key).send().await?;

    let data = resp.body.collect().await?;
    let mut decoder = GzDecoder::new(data.reader());
    let mut raw_log = String::new();
    decoder
        .read_to_string(&mut raw_log)
        .context("failed to decompress log")?;
    Ok(raw_log)
}

/// Upload a classification for `job_id` to S3. `body` should be a serialized
/// instance of `SerializedMatch`.
pub async fn upload_classification_s3(
    client: &s3::Client,
    job_id: usize,
    body: String,
) -> Result<()> {
    client
        .put_object()
        .bucket(BUCKET_NAME)
        .key(format!("classification/{job_id}"))
        .content_type("application/json")
        .body(ByteStream::from(Bytes::from(body)))
        .send()
        .await?;
    info!("SUCCESS upload classification to s3 for job {}", job_id);
    Ok(())
}

/// Mutates the DynamoDB object for `job_id` to include the `SerializedMatch`.
///
/// The write only lands on a job item that already holds its `id`, i.e. one the
/// workflow_job webhook has stored. Without that condition an early
/// classification (keep-going temp logs are classified while the job runs)
/// creates a key-only item, which the DynamoDB->ClickHouse replicator turns
/// into an `id = 0` row in `default.workflow_job` that is never replaced. The
/// webhook's later whole-item `put` would overwrite such an early
/// classification anyway, so skipping it loses nothing.
pub async fn upload_classification_dynamo(
    client: &dynamodb::Client,
    repo: &str,
    job_id: usize,
    best_match: &SerializedMatch,
    is_temp_log: bool,
) -> Result<()> {
    let attribute_name = if is_temp_log {
        "torchci_classification_temp"
    } else {
        "torchci_classification"
    };
    let result = client
        .update_item()
        .table_name("torchci-workflow-job")
        .key(
            "dynamoKey",
            to_attribute_value(format!("{}/{}", repo, job_id))?,
        )
        .update_expression("SET #attr = :classification")
        .condition_expression("attribute_exists(#id)")
        .expression_attribute_names("#attr", attribute_name)
        .expression_attribute_names("#id", "id")
        .expression_attribute_values(":classification", to_attribute_value(best_match)?)
        .send()
        .await;
    match result {
        Ok(_) => {
            info!("SUCCESS upload classification to dynamo for job {}", job_id);
            Ok(())
        }
        Err(err)
            if matches!(
                err.as_service_error(),
                Some(UpdateItemError::ConditionalCheckFailedException(_))
            ) =>
        {
            info!(
                "SKIP upload {} to dynamo for job {}: no full job item yet",
                attribute_name, job_id
            );
            Ok(())
        }
        Err(err) => Err(err.into()),
    }
}

#[cfg(test)]
mod test {
    use super::*;
    use aws_sdk_dynamodb::config::{Credentials, Region};
    use aws_smithy_runtime_api::client::http::{
        http_client_fn, HttpConnector, HttpConnectorFuture, SharedHttpConnector,
    };
    use aws_smithy_runtime_api::client::orchestrator::{HttpRequest, HttpResponse};
    use aws_smithy_runtime_api::http::StatusCode;
    use aws_smithy_types::body::SdkBody;
    use std::sync::{Arc, Mutex};

    /// Answers every request with one canned response and records the bodies sent.
    #[derive(Debug, Clone)]
    struct ReplayDynamo {
        status: u16,
        payload: String,
        sent: Arc<Mutex<Vec<String>>>,
    }

    impl HttpConnector for ReplayDynamo {
        fn call(&self, request: HttpRequest) -> HttpConnectorFuture {
            let body = String::from_utf8_lossy(
                request
                    .body()
                    .bytes()
                    .expect("an UpdateItem request body is buffered, not streaming"),
            )
            .into_owned();
            self.sent.lock().unwrap().push(body);
            HttpConnectorFuture::ready(Ok(HttpResponse::new(
                StatusCode::try_from(self.status).unwrap(),
                SdkBody::from(self.payload.clone()),
            )))
        }
    }

    /// A real DynamoDB client on a replayed transport, retries off so every
    /// recorded request is one the classifier made.
    fn replay_dynamo(status: u16, payload: &str) -> (dynamodb::Client, Arc<Mutex<Vec<String>>>) {
        let replay = ReplayDynamo {
            status,
            payload: payload.to_string(),
            sent: Arc::new(Mutex::new(Vec::new())),
        };
        let sent = replay.sent.clone();
        let config = dynamodb::Config::builder()
            .behavior_version(BehaviorVersion::latest())
            .region(Region::new("us-east-1"))
            .credentials_provider(Credentials::new("ak", "sk", None, None, "test"))
            .retry_config(dynamodb::config::retry::RetryConfig::disabled())
            .http_client(http_client_fn(move |_, _| {
                SharedHttpConnector::new(replay.clone())
            }))
            .build();
        (dynamodb::Client::from_conf(config), sent)
    }

    fn a_match() -> SerializedMatch {
        SerializedMatch {
            rule: "Python ModuleNotFoundError".into(),
            line: "ModuleNotFoundError: No module named 'triton'".into(),
            line_num: 42,
            captures: vec!["triton".into()],
            context: vec![],
        }
    }

    fn dynamo_error(error_type: &str) -> String {
        serde_json::json!({
            "__type": format!("com.amazonaws.dynamodb.v20120810#{error_type}"),
            "message": "boom"
        })
        .to_string()
    }

    #[tokio::test]
    async fn update_only_lands_on_an_item_that_holds_its_id() {
        let (client, sent) = replay_dynamo(200, "{}");

        upload_classification_dynamo(&client, "pytorch/pytorch", 143671251365, &a_match(), true)
            .await
            .unwrap();

        let sent = sent.lock().unwrap();
        assert_eq!(sent.len(), 1);
        let body: serde_json::Value = serde_json::from_str(&sent[0]).unwrap();
        assert_eq!(body["TableName"], "torchci-workflow-job");
        assert_eq!(
            body["Key"]["dynamoKey"]["S"],
            "pytorch/pytorch/143671251365"
        );
        assert_eq!(body["ConditionExpression"], "attribute_exists(#id)");
        assert_eq!(body["UpdateExpression"], "SET #attr = :classification");
        assert_eq!(body["ExpressionAttributeNames"]["#id"], "id");
        assert_eq!(
            body["ExpressionAttributeNames"]["#attr"],
            "torchci_classification_temp"
        );
        assert_eq!(
            body["ExpressionAttributeValues"][":classification"]["M"]["rule"]["S"],
            "Python ModuleNotFoundError"
        );
        // The legacy parameter cannot be combined with expressions.
        assert!(body.get("AttributeUpdates").is_none());
    }

    #[tokio::test]
    async fn final_log_writes_torchci_classification() {
        let (client, sent) = replay_dynamo(200, "{}");

        upload_classification_dynamo(&client, "pytorch/vision", 7, &a_match(), false)
            .await
            .unwrap();

        let body: serde_json::Value = serde_json::from_str(&sent.lock().unwrap()[0]).unwrap();
        assert_eq!(body["Key"]["dynamoKey"]["S"], "pytorch/vision/7");
        assert_eq!(
            body["ExpressionAttributeNames"]["#attr"],
            "torchci_classification"
        );
    }

    #[tokio::test]
    async fn a_missing_job_item_is_skipped_not_failed() {
        let (client, sent) = replay_dynamo(400, &dynamo_error("ConditionalCheckFailedException"));

        let result =
            upload_classification_dynamo(&client, "pytorch/pytorch", 1, &a_match(), true).await;

        assert!(result.is_ok(), "{result:?}");
        assert_eq!(sent.lock().unwrap().len(), 1);
    }

    #[tokio::test]
    async fn other_dynamo_errors_still_fail() {
        let (client, _) = replay_dynamo(400, &dynamo_error("ResourceNotFoundException"));

        let result =
            upload_classification_dynamo(&client, "pytorch/pytorch", 1, &a_match(), false).await;

        assert!(result.is_err());
    }
}
