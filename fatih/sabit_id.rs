//! Fatih Destek: ana makinede sabitlenen ID.
//!
//! IDSabitle.bat tarafindan HKLM altina yazilir (yalnizca yonetici degistirebilir).
//! Kayit yoksa program her zamanki gibi davranir.

#[cfg(windows)]
const ANAHTAR: &str = "SOFTWARE\\FatihBilgisayar\\FatihDestek";

#[cfg(windows)]
#[link(name = "advapi32")]
extern "system" {
    fn RegGetValueW(
        hkey: isize,
        subkey: *const u16,
        value: *const u16,
        flags: u32,
        kind: *mut u32,
        data: *mut u16,
        size: *mut u32,
    ) -> i32;
}

#[cfg(windows)]
fn oku(ad: &str) -> Option<String> {
    const HKLM: isize = 0x8000_0002_u32 as i32 as isize;
    const RRF_RT_REG_SZ: u32 = 0x2;
    const RRF_SUBKEY_WOW6464KEY: u32 = 0x0001_0000;
    let genis = |s: &str| s.encode_utf16().chain(Some(0)).collect::<Vec<u16>>();
    let (anahtar, ad) = (genis(ANAHTAR), genis(ad));
    let mut veri = [0u16; 256];
    let mut boyut = std::mem::size_of_val(&veri) as u32;
    let sonuc = unsafe {
        RegGetValueW(
            HKLM,
            anahtar.as_ptr(),
            ad.as_ptr(),
            RRF_RT_REG_SZ | RRF_SUBKEY_WOW6464KEY,
            std::ptr::null_mut(),
            veri.as_mut_ptr(),
            &mut boyut,
        )
    };
    if sonuc != 0 {
        return None;
    }
    let son = veri.iter().position(|c| *c == 0).unwrap_or(veri.len());
    Some(String::from_utf16_lossy(&veri[..son]))
}

#[cfg(all(not(windows), not(test)))]
fn oku(_ad: &str) -> Option<String> {
    None
}

#[cfg(all(not(windows), test))]
fn oku(ad: &str) -> Option<String> {
    std::env::var(format!("FATIH_TEST_{ad}")).ok()
}

fn gecerli_id(id: &str) -> bool {
    (6..=16).contains(&id.len()) && id.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
}

pub fn id() -> Option<String> {
    oku("SabitId").map(|s| s.trim().to_owned()).filter(|s| gecerli_id(s))
}

/// Sabitleme anindaki makine kimligi. Format sonrasi yedek geri yuklenince
/// sunucu ID'yi ayni bilgisayar olarak tanisin diye kayitta bu gonderilir.
pub fn uuid() -> Option<Vec<u8>> {
    id()?;
    oku("SabitUuid")
        .map(|s| s.trim().as_bytes().to_vec())
        .filter(|s| !s.is_empty())
}

#[cfg(test)]
mod tests {
    use crate::config::Config;

    #[test]
    fn sabit_id_degismez() {
        std::env::set_var("FATIH_TEST_SabitId", "123456789");
        std::env::set_var("FATIH_TEST_SabitUuid", "makine-1");
        assert_eq!(Config::get_id(), "123456789");
        Config::update_id();
        assert_eq!(Config::get_id(), "123456789");
        Config::set_id("987654321");
        assert_eq!(Config::get_id(), "123456789");
        assert_eq!(super::uuid().as_deref(), Some(&b"makine-1"[..]));

        std::env::set_var("FATIH_TEST_SabitId", "x y");
        assert_eq!(super::id(), None);
        std::env::remove_var("FATIH_TEST_SabitId");
        assert_eq!(super::uuid(), None);
        Config::set_id("987654321");
        assert_eq!(Config::get_id(), "987654321");
    }
}
