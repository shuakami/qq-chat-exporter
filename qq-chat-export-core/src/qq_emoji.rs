//! 本地打包的 QQ 原生表情 PNG 资源（源自 MIT 协议的 `koishijs/QFace`）。
//!
//! 二进制格式 `QFE1`：
//! - `0..4`: 魔数 `b"QFE1"`
//! - `4..8`: 条目数 `u32`（小端）
//! - `8..8 + count * 10`: 按 `id` 升序排列的索引表，每条 10 字节
//!   (`id: u16`, `offset: u32`, `len: u32`，均为小端)
//! - 其余部分：连续拼接的 PNG 原始字节。

use base64::Engine as _;

static PACK_BYTES: &[u8] = include_bytes!("../assets/qq_emoji.pack");

const MAGIC: &[u8; 4] = b"QFE1";
const HEADER_LEN: usize = 8;
const ENTRY_LEN: usize = 10;

/// 按 QQ 表情数字 ID 查找随包分发的本地 PNG 字节。
#[must_use]
pub fn get_png(face_id: u16) -> Option<&'static [u8]> {
    if PACK_BYTES.len() < HEADER_LEN || &PACK_BYTES[0..4] != MAGIC {
        return None;
    }
    let count = u32::from_le_bytes(PACK_BYTES[4..8].try_into().ok()?) as usize;
    let table_end = HEADER_LEN.checked_add(count.checked_mul(ENTRY_LEN)?)?;
    if table_end > PACK_BYTES.len() {
        return None;
    }

    let mut lo = 0usize;
    let mut hi = count;
    while lo < hi {
        let mid = lo + (hi - lo) / 2;
        let pos = HEADER_LEN + mid * ENTRY_LEN;
        let mid_id = u16::from_le_bytes([PACK_BYTES[pos], PACK_BYTES[pos + 1]]);
        match mid_id.cmp(&face_id) {
            std::cmp::Ordering::Equal => {
                let offset =
                    u32::from_le_bytes(PACK_BYTES[pos + 2..pos + 6].try_into().ok()?) as usize;
                let len =
                    u32::from_le_bytes(PACK_BYTES[pos + 6..pos + 10].try_into().ok()?) as usize;
                let end = offset.checked_add(len)?;
                return PACK_BYTES.get(offset..end);
            }
            std::cmp::Ordering::Less => lo = mid + 1,
            std::cmp::Ordering::Greater => hi = mid,
        }
    }
    None
}

/// 按 QQ 表情数字 ID 返回可直接嵌入 HTML 的 `data:image/png;base64,...` URI。
#[must_use]
pub fn get_data_uri(face_id: u16) -> Option<String> {
    let bytes = get_png(face_id)?;
    let encoded = base64::engine::general_purpose::STANDARD.encode(bytes);
    Some(format!("data:image/png;base64,{encoded}"))
}

#[cfg(test)]
mod tests {
    use super::{get_data_uri, get_png};

    const PNG_SIGNATURE: &[u8; 8] = b"\x89PNG\r\n\x1a\n";

    #[test]
    fn bundled_common_faces_are_valid_pngs() {
        for id in [76, 359, 364] {
            let bytes = get_png(id).unwrap_or_else(|| panic!("missing bundled face {id}"));
            assert!(
                bytes.starts_with(PNG_SIGNATURE),
                "bundled face {id} is not a valid PNG"
            );
        }
        assert!(get_png(65535).is_none());

        let uri = get_data_uri(76).expect("missing data uri for face 76");
        assert!(uri.starts_with("data:image/png;base64,"));
    }
}
