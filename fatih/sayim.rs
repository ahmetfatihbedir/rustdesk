//! Fatih Destek: kac bilgisayara kurulu oldugunu yonetim paneline bildirir.
//! Gonderilen: makine kimliginin ozeti, ID, bilgisayar adi, isletim sistemi, surum, kurulu mu.

use hbb_common::{
    config::{option2bool, Config},
    tokio,
};
use serde_json::json;
use sha2::{Digest, Sha256};
use std::time::Duration;

const PANEL: &str = "@PANEL@";
const ILK_BEKLEME: Duration = Duration::from_secs(60);
const ARALIK: Duration = Duration::from_secs(10 * 60);
const LOG_ARALIGI: Duration = Duration::from_secs(6 * 3600);

pub fn baslat() {
    std::thread::spawn(dongu);
}

#[tokio::main(flavor = "current_thread")]
async fn dongu() {
    tokio::time::sleep(ILK_BEKLEME).await;
    loop {
        if !option2bool("stop-service", &Config::get_option("stop-service")) {
            if let Err(err) = bildir().await {
                hbb_common::throttled_log!(LOG_ARALIGI, warn, "Sayim bildirilemedi: {err}");
            }
        }
        tokio::time::sleep(ARALIK).await;
    }
}

async fn bildir() -> hbb_common::ResultType<()> {
    let ozet: String = Sha256::digest(hbb_common::sabit_id::uuid().unwrap_or_else(hbb_common::get_uuid))
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect();
    let bilgi = crate::get_sysinfo();
    let govde = json!({
        "makine": ozet,
        "rd_id": Config::get_id(),
        "bilgisayar": bilgi["hostname"],
        "isletim": bilgi["os"],
        "surum": crate::VERSION,
        "kurulu": crate::platform::is_installed(),
    });
    crate::post_request(format!("{PANEL}/api/v1/sayim"), govde.to_string(), "").await?;
    Ok(())
}
