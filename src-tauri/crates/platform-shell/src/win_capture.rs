//! Lightweight native window screenshot capture & process memory sampling.

use base64::Engine as _;

#[cfg(windows)]
pub fn capture_window_png_base64(hwnd_raw: isize) -> Option<String> {
    use crc32fast::Hasher;
    use flate2::{write::ZlibEncoder, Compression};
    use std::io::Write;
    use windows_sys::Win32::Foundation::{HWND, RECT};
    use windows_sys::Win32::Graphics::Gdi::{
        BitBlt, CreateCompatibleBitmap, CreateCompatibleDC, DeleteDC, DeleteObject, GetDC,
        GetDIBits, ReleaseDC, SelectObject, BITMAPINFO, BITMAPINFOHEADER, BI_RGB, DIB_RGB_COLORS,
        HDC, SRCCOPY,
    };
    use windows_sys::Win32::UI::WindowsAndMessaging::GetWindowRect;

    #[link(name = "user32")]
    extern "system" {
        fn PrintWindow(hwnd: HWND, hdcblt: HDC, nflags: u32) -> i32;
    }

    const PW_RENDERFULLCONTENT: u32 = 0x0000_0002;
    const MAX_WIDTH: usize = 1280;

    let hwnd = hwnd_raw as HWND;
    if hwnd.is_null() {
        return None;
    }

    let (w, h, bgra) = unsafe {
        let mut rect = RECT { left: 0, top: 0, right: 0, bottom: 0 };
        if GetWindowRect(hwnd, &mut rect) == 0 {
            return None;
        }
        let width = (rect.right - rect.left).max(0) as usize;
        let height = (rect.bottom - rect.top).max(0) as usize;
        if width < 16 || height < 16 || width > 4096 || height > 4096 {
            return None;
        }

        let hdc_screen = GetDC(hwnd);
        if hdc_screen.is_null() {
            return None;
        }
        let hdc_mem = CreateCompatibleDC(hdc_screen);
        let hbm = CreateCompatibleBitmap(hdc_screen, width as i32, height as i32);
        if hdc_mem.is_null() || hbm.is_null() {
            if !hdc_mem.is_null() {
                DeleteDC(hdc_mem);
            }
            if !hbm.is_null() {
                DeleteObject(hbm as _);
            }
            ReleaseDC(hwnd, hdc_screen);
            return None;
        }
        let old = SelectObject(hdc_mem, hbm as _);
        let ok = PrintWindow(hwnd, hdc_mem, PW_RENDERFULLCONTENT) != 0
            || BitBlt(hdc_mem, 0, 0, width as i32, height as i32, hdc_screen, 0, 0, SRCCOPY) != 0;

        let mut buf = vec![0u8; width * height * 4];
        let mut bmi = BITMAPINFO {
            bmiHeader: BITMAPINFOHEADER {
                biSize: std::mem::size_of::<BITMAPINFOHEADER>() as u32,
                biWidth: width as i32,
                biHeight: -(height as i32), // top-down rows
                biPlanes: 1,
                biBitCount: 32,
                biCompression: BI_RGB,
                biSizeImage: 0,
                biXPelsPerMeter: 0,
                biYPelsPerMeter: 0,
                biClrUsed: 0,
                biClrImportant: 0,
            },
            bmiColors: [std::mem::zeroed()],
        };
        let got_lines = if ok {
            GetDIBits(
                hdc_mem,
                hbm,
                0,
                height as u32,
                buf.as_mut_ptr() as *mut _,
                &mut bmi,
                DIB_RGB_COLORS,
            )
        } else {
            0
        };
        SelectObject(hdc_mem, old);
        DeleteObject(hbm as _);
        DeleteDC(hdc_mem);
        ReleaseDC(hwnd, hdc_screen);
        if got_lines == 0 {
            return None;
        }
        (width, height, buf)
    };

    // Nearest-neighbor downscale if wider than MAX_WIDTH so bundles stay compact
    let scale = if w > MAX_WIDTH { (w as f64) / (MAX_WIDTH as f64) } else { 1.0 };
    let out_w = ((w as f64) / scale).round().max(1.0) as usize;
    let out_h = ((h as f64) / scale).round().max(1.0) as usize;

    let mut raw_scanlines = Vec::with_capacity(out_h * (1 + out_w * 3));
    for oy in 0..out_h {
        raw_scanlines.push(0u8); // PNG filter type 0 (None)
        let sy = ((oy as f64) * scale).floor().min((h - 1) as f64) as usize;
        for ox in 0..out_w {
            let sx = ((ox as f64) * scale).floor().min((w - 1) as f64) as usize;
            let idx = (sy * w + sx) * 4;
            raw_scanlines.push(bgra[idx + 2]); // R
            raw_scanlines.push(bgra[idx + 1]); // G
            raw_scanlines.push(bgra[idx]); // B
        }
    }

    let mut encoder = ZlibEncoder::new(Vec::new(), Compression::fast());
    encoder.write_all(&raw_scanlines).ok()?;
    let idat = encoder.finish().ok()?;

    let write_chunk = |png: &mut Vec<u8>, tag: &[u8; 4], data: &[u8]| {
        png.extend_from_slice(&(data.len() as u32).to_be_bytes());
        png.extend_from_slice(tag);
        png.extend_from_slice(data);
        let mut crc = Hasher::new();
        crc.update(tag);
        crc.update(data);
        png.extend_from_slice(&crc.finalize().to_be_bytes());
    };

    let mut png = Vec::with_capacity(idat.len() + 64);
    png.extend_from_slice(&[137, 80, 78, 71, 13, 10, 26, 10]);
    let mut ihdr = Vec::with_capacity(13);
    ihdr.extend_from_slice(&(out_w as u32).to_be_bytes());
    ihdr.extend_from_slice(&(out_h as u32).to_be_bytes());
    ihdr.extend_from_slice(&[8, 2, 0, 0, 0]); // 8-bit RGB
    write_chunk(&mut png, b"IHDR", &ihdr);
    write_chunk(&mut png, b"IDAT", &idat);
    write_chunk(&mut png, b"IEND", &[]);

    Some(base64::engine::general_purpose::STANDARD.encode(png))
}

#[cfg(not(windows))]
pub fn capture_window_png_base64(_hwnd_raw: isize) -> Option<String> {
    None
}

#[cfg(windows)]
pub fn sample_process_memory_mb() -> Option<(f64, f64)> {
    use windows_sys::Win32::System::ProcessStatus::{
        K32GetProcessMemoryInfo, PROCESS_MEMORY_COUNTERS_EX,
    };
    use windows_sys::Win32::System::Threading::GetCurrentProcess;

    unsafe {
        let mut counters: PROCESS_MEMORY_COUNTERS_EX = std::mem::zeroed();
        counters.cb = std::mem::size_of::<PROCESS_MEMORY_COUNTERS_EX>() as u32;
        if K32GetProcessMemoryInfo(
            GetCurrentProcess(),
            (&mut counters as *mut PROCESS_MEMORY_COUNTERS_EX).cast(),
            counters.cb,
        ) == 0
        {
            return None;
        }
        let ws = (counters.WorkingSetSize as f64) / (1024.0 * 1024.0);
        let priv_b = (counters.PrivateUsage as f64) / (1024.0 * 1024.0);
        Some(((ws * 10.0).round() / 10.0, (priv_b * 10.0).round() / 10.0))
    }
}

#[cfg(not(windows))]
pub fn sample_process_memory_mb() -> Option<(f64, f64)> {
    None
}
