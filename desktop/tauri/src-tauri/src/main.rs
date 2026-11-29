#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use once_cell::sync::Lazy;
use std::{
  collections::VecDeque,
  io::{BufRead, BufReader, ErrorKind, Read},
  net::{TcpListener, ToSocketAddrs},
  process::{Child, Command, Stdio},
  sync::{
    atomic::{AtomicBool, Ordering},
    Arc, Mutex,
  },
  time::Duration,
};
use tauri::{
  AppHandle,
  Manager,
  WindowEvent,
  Emitter,
  menu::{MenuBuilder, MenuItemBuilder, CheckMenuItemBuilder},
  tray::{TrayIconBuilder, TrayIconEvent, MouseButton, MouseButtonState},
  RunEvent,
};
use tauri_plugin_single_instance::init as single_instance;
use tokio::time::sleep;
#[cfg(target_os = "windows")]
use windows::{core::w, Win32::System::Registry::*};

// Constants
const DEFAULT_PORT: u16 = 8181;
const FALLBACK_PORT_END: u16 = 8199;
const SERVER_READY_TIMEOUT_SECS: u64 = 60;
const SERVER_RESTART_TIMEOUT_SECS: u64 = 45;
const PROCESS_WAIT_TIMEOUT_MS: u64 = 200;
const GRACEFUL_SHUTDOWN_WAIT_MS: u64 = 50;
const POLL_INTERVAL_MS: u64 = 10;
const HTTP_POLL_INTERVAL_MS: u64 = 250;
const HTTP_PROBE_TIMEOUT_SECS: u64 = 2;
const MAX_LOG_LINES: usize = 40;

#[cfg(target_os = "windows")]
const CREATE_NO_WINDOW: u32 = 0x08000000;

static SERVER_STATE: Lazy<Arc<Mutex<Option<ServerProcess>>>> = Lazy::new(|| Arc::new(Mutex::new(None)));
static SHOULD_EXIT: Lazy<Arc<Mutex<bool>>> = Lazy::new(|| Arc::new(Mutex::new(false)));
static MINIMIZE_TO_TRAY: Lazy<Arc<Mutex<bool>>> = Lazy::new(|| Arc::new(Mutex::new(false)));
static STARTUP_ENABLED: Lazy<Arc<Mutex<bool>>> = Lazy::new(|| Arc::new(Mutex::new(false)));
static ACTIVE_PORT: Lazy<Arc<Mutex<u16>>> = Lazy::new(|| Arc::new(Mutex::new(DEFAULT_PORT)));
static SERVER_LOGS: Lazy<Arc<Mutex<VecDeque<String>>>> = Lazy::new(|| Arc::new(Mutex::new(VecDeque::new())));
static STARTUP_GENERATION: Lazy<Arc<Mutex<u64>>> = Lazy::new(|| Arc::new(Mutex::new(0)));
static SERVER_READY: AtomicBool = AtomicBool::new(false);
static LAST_STATUS_MESSAGE: Lazy<Arc<Mutex<Option<String>>>> = Lazy::new(|| Arc::new(Mutex::new(None)));
static LAST_STARTUP_ERROR: Lazy<Arc<Mutex<Option<ServerErrorPayload>>>> = Lazy::new(|| Arc::new(Mutex::new(None)));

#[derive(Clone, serde::Serialize)]
struct ServerErrorPayload {
  message: String,
  details: String,
}

#[derive(Clone, serde::Serialize)]
struct StartupUiState {
  status: Option<String>,
  error: Option<ServerErrorPayload>,
}

enum ReadyOutcome {
  Ready { setup_required: bool },
  ProcessExited(Option<i32>),
  AuthUnusable,
  Superseded,
  TimedOut,
}

#[cfg(all(windows, feature = "winjob"))]
struct JobHandle(usize);

#[cfg(all(windows, feature = "winjob"))]
impl JobHandle {
  fn as_raw(&self) -> windows::Win32::Foundation::HANDLE {
    windows::Win32::Foundation::HANDLE(self.0 as _)
  }
}

#[cfg(all(windows, feature = "winjob"))]
impl Drop for JobHandle {
  fn drop(&mut self) {
    unsafe {
      let _ = windows::Win32::Foundation::CloseHandle(self.as_raw());
    }
  }
}

struct ServerProcess {
  child: Child,
  #[cfg(all(windows, feature = "winjob"))]
  job: Option<JobHandle>,
}

#[derive(Debug, Clone)]
struct AppConfig {
  args: Vec<String>,
}

fn get_fallback_binary_name() -> &'static str {
  if cfg!(target_os = "windows") { "qbit-manage.exe" } else { "qbit-manage" }
}

fn app_config(app: &AppHandle) -> AppConfig {
  // Collect command-line arguments (skip the first one which is the executable path)
  let args: Vec<String> = std::env::args().skip(1).collect();

  // log for debug
  let _ = app.emit("app-config", format!("args={args:?}"));

  AppConfig { args }
}

fn load_minimize_setting(app: &AppHandle) -> bool {
  match app.path().app_data_dir() {
    Ok(data_dir) => {
      let file = data_dir.join("minimize_to_tray.txt");
      println!("Loading minimize setting from: {:?}", file);

      if file.exists() {
        match std::fs::read_to_string(&file) {
          Ok(content) => {
            let value = content.trim() == "true";
            println!("Loaded minimize setting: {} (content: '{}')", value, content.trim());
            value
          }
          Err(e) => {
            eprintln!("Failed to read minimize setting file: {}", e);
            false
          }
        }
      } else {
        println!("Minimize setting file does not exist, defaulting to false");
        false
      }
    }
    Err(e) => {
      eprintln!("Failed to get app data directory: {}", e);
      false
    }
  }
}

fn save_minimize_setting(app: &AppHandle, value: bool) {
  if let Ok(data_dir) = app.path().app_data_dir() {
    // Ensure the directory exists
    if let Err(e) = std::fs::create_dir_all(&data_dir) {
      eprintln!("Failed to create app data directory: {}", e);
      return;
    }

    let file = data_dir.join("minimize_to_tray.txt");
    if let Err(e) = std::fs::write(&file, if value { "true" } else { "false" }) {
      eprintln!("Failed to save minimize setting to {:?}: {}", file, e);
    } else {
      println!("Successfully saved minimize setting: {} to {:?}", value, file);
    }
  } else {
    eprintln!("Failed to get app data directory");
  }
}

#[cfg(target_os = "windows")]
fn is_startup_enabled() -> bool {
  unsafe {
    let mut hkey = HKEY::default();
    if RegOpenKeyExW(HKEY_CURRENT_USER, w!("Software\\Microsoft\\Windows\\CurrentVersion\\Run"), None, KEY_READ, &mut hkey).is_ok() {
      let mut buffer = [0u16; 260];
      let mut size = (buffer.len() * 2) as u32;
      let result = RegQueryValueExW(hkey, w!("qbit-manage-desktop"), None, None, Some(buffer.as_mut_ptr() as *mut _), Some(&mut size));
      let _ = RegCloseKey(hkey);
      result.is_ok()
    } else {
      false
    }
  }
}

#[cfg(target_os = "windows")]
fn set_startup_enabled(enabled: bool) {
  unsafe {
    let mut hkey = HKEY::default();
    if RegOpenKeyExW(HKEY_CURRENT_USER, w!("Software\\Microsoft\\Windows\\CurrentVersion\\Run"), None, KEY_SET_VALUE, &mut hkey).is_ok() {
      if enabled {
        if let Ok(exe_path) = std::env::current_exe() {
          if let Some(path_str) = exe_path.to_str() {
            let wide_path: Vec<u16> = path_str.encode_utf16().chain(std::iter::once(0)).collect();
            let data_bytes = std::slice::from_raw_parts(wide_path.as_ptr() as *const u8, wide_path.len() * 2);
            let _ = RegSetValueExW(hkey, w!("qbit-manage-desktop"), None, REG_SZ, Some(data_bytes));
          }
        }
      } else {
        let _ = RegDeleteValueW(hkey, w!("qbit-manage-desktop"));
      }
      let _ = RegCloseKey(hkey);
    }
  }
}

#[cfg(any(target_os = "macos", target_os = "linux"))]
fn get_startup_file_path() -> Option<std::path::PathBuf> {
  std::env::var("HOME").ok().map(|home| {
    #[cfg(target_os = "macos")]
    return std::path::PathBuf::from(format!("{}/Library/LaunchAgents/com.qbit-manage.desktop.plist", home));

    #[cfg(target_os = "linux")]
    return std::path::PathBuf::from(format!("{}/.config/autostart/qbit-manage.desktop", home));
  })
}

#[cfg(target_os = "macos")]
fn is_startup_enabled() -> bool {
  get_startup_file_path().map_or(false, |path| path.exists())
}

#[cfg(target_os = "macos")]
fn set_startup_enabled(enabled: bool) {
  if let Some(plist_path) = get_startup_file_path() {
    if enabled {
      if let Ok(exe_path) = std::env::current_exe() {
        if let Some(path_str) = exe_path.to_str() {
          let plist_content = format!(r#"<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.qbit-manage.desktop</string>
    <key>ProgramArguments</key>
    <array>
        <string>{}</string>
    </array>
    <key>RunAtLoad</key>
    <true/>
</dict>
</plist>"#, path_str);
          let _ = std::fs::write(&plist_path, plist_content);
        }
      }
    } else {
      let _ = std::fs::remove_file(&plist_path);
    }
  }
}

#[cfg(target_os = "linux")]
fn is_startup_enabled() -> bool {
  get_startup_file_path().map_or(false, |path| path.exists())
}

#[cfg(target_os = "linux")]
fn set_startup_enabled(enabled: bool) {
  if let Some(desktop_path) = get_startup_file_path() {
    if enabled {
      if let Ok(exe_path) = std::env::current_exe() {
        if let Some(path_str) = exe_path.to_str() {
          let desktop_content = format!(r#"[Desktop Entry]
Type=Application
Exec={}
Hidden=false
NoDisplay=false
X-GNOME-Autostart-enabled=true
Name=qbit-manage
Comment=Start qbit-manage on login"#, path_str);
          if let Some(dir) = desktop_path.parent() {
            let _ = std::fs::create_dir_all(dir);
          }
          let _ = std::fs::write(&desktop_path, desktop_content);
        }
      }
    } else {
      let _ = std::fs::remove_file(&desktop_path);
    }
  }
}

fn wait_for_process_exit(child: &mut Child, timeout: Duration) {
  let start = std::time::Instant::now();
  while start.elapsed() < timeout {
    match child.try_wait() {
      Ok(Some(_)) => break, // Process has exited
      Ok(None) => {
        // Process still running, wait a bit more
        std::thread::sleep(Duration::from_millis(POLL_INTERVAL_MS));
      }
      Err(_) => break, // Error occurred, assume process is gone
    }
  }
}

fn parse_port_from_args_with_env(args: &[String], qbt_port_env: Option<&str>) -> (u16, bool) {
  // QBT_PORT wins over --port/-p in qbit_manage.py (via get_arg)
  if let Some(val) = qbt_port_env {
    if let Ok(p) = val.trim().parse::<u16>() {
      if p > 0 {
        return (p, true);
      }
    }
  }
  // CLI args next
  let mut i = 0;
  while i < args.len() {
    let arg = &args[i];
    if arg == "--port" || arg == "-p" {
      if i + 1 < args.len() {
        if let Ok(p) = args[i + 1].parse::<u16>() {
          if p > 0 {
            return (p, true);
          }
        }
      }
    } else if let Some(rest) = arg.strip_prefix("--port=") {
      if let Ok(p) = rest.parse::<u16>() {
        if p > 0 {
          return (p, true);
        }
      }
    }
    i += 1;
  }
  // Default
  (DEFAULT_PORT, false)
}

fn parse_port_from_args(args: &[String]) -> (u16, bool) {
  let env_port = std::env::var("QBT_PORT").ok();
  parse_port_from_args_with_env(args, env_port.as_deref())
}

fn parse_base_url_from_args_with_env(args: &[String], qbt_base_url_env: Option<&str>) -> Option<String> {
  // QBT_BASE_URL wins over --base-url in qbit_manage.py (via get_arg)
  if let Some(val) = qbt_base_url_env {
    if !val.is_empty() {
      let s = val.trim().trim_start_matches('/').to_string();
      return if s.is_empty() { None } else { Some(s) };
    }
  }
  // CLI args next
  let mut i = 0;
  while i < args.len() {
    let arg = &args[i];
    if arg == "--base-url" || arg == "--base_url" || arg == "-b" {
      if i + 1 < args.len() {
        let s = args[i + 1].trim().trim_start_matches('/').to_string();
        return if s.is_empty() { None } else { Some(s) };
      }
    } else if let Some(rest) = arg.strip_prefix("--base-url=")
      .or_else(|| arg.strip_prefix("--base_url="))
    {
      let s = rest.trim().trim_start_matches('/').to_string();
      return if s.is_empty() { None } else { Some(s) };
    }
    i += 1;
  }
  None
}

fn parse_base_url_from_args(args: &[String]) -> Option<String> {
  let env_base_url = std::env::var("QBT_BASE_URL").ok();
  parse_base_url_from_args_with_env(args, env_base_url.as_deref())
}

fn parse_host_from_args_with_env(args: &[String], qbt_host_env: Option<&str>) -> String {
  // QBT_HOST wins over --host in the server, so the launcher must poll the same address
  if let Some(v) = qbt_host_env {
    let s = v.trim().to_string();
    if !s.is_empty() {
      return s;
    }
  }
  // CLI args next
  let mut i = 0;
  while i < args.len() {
    let arg = &args[i];
    if arg == "--host" || arg == "-H" {
      if i + 1 < args.len() {
        let s = args[i + 1].trim().to_string();
        if !s.is_empty() {
          return s;
        }
      }
    } else if let Some(rest) = arg.strip_prefix("--host=") {
      let s = rest.trim().to_string();
      if !s.is_empty() {
        return s;
      }
    }
    i += 1;
  }
  // Default host for desktop client to connect to local server
  "127.0.0.1".to_string()
}

fn parse_host_from_args(args: &[String]) -> String {
  let env_host = std::env::var("QBT_HOST").ok();
  parse_host_from_args_with_env(args, env_host.as_deref())
}

fn client_connect_host(bind_host: &str) -> String {
  let trimmed = bind_host.trim().trim_matches(|c| c == '[' || c == ']');
  if trimmed.is_empty() || trimmed == "0.0.0.0" {
    "127.0.0.1".to_string()
  } else if trimmed == "::" {
    "[::1]".to_string()
  } else if trimmed.contains(':') {
    format!("[{}]", trimmed)
  } else {
    trimmed.to_string()
  }
}

fn build_server_url_for_port(args: &[String], port: u16) -> String {
  let host = client_connect_host(&parse_host_from_args(args));
  match parse_base_url_from_args(args) {
    Some(b) => format!("http://{}:{}/{}", host, port, b),
    None => format!("http://{}:{}", host, port),
  }
}

fn build_health_url_for_port(args: &[String], port: u16) -> String {
  format!("{}/api/health", build_server_url_for_port(args, port).trim_end_matches('/'))
}

fn build_desktop_setup_url_for_port(args: &[String], port: u16) -> String {
  format!("{}/auth/desktop-setup", build_server_url_for_port(args, port).trim_end_matches('/'))
}

fn build_redirect_url_for_port(args: &[String], port: u16, setup_token: Option<&str>) -> String {
  let base = build_server_url_for_port(args, port);
  match setup_token {
    Some(token) if !token.is_empty() => format!("{}/login#setup_token={}", base.trim_end_matches('/'), token),
    _ => base,
  }
}

#[cfg(target_os = "windows")]
fn fill_random_bytes(buf: &mut [u8]) -> Result<(), String> {
  #[link(name = "advapi32")]
  extern "system" {
    #[link_name = "SystemFunction036"]
    fn rtl_gen_random(random_buffer: *mut u8, random_buffer_length: u32) -> u8;
  }
  let ok = unsafe { rtl_gen_random(buf.as_mut_ptr(), buf.len() as u32) };
  if ok == 0 {
    return Err("Failed to generate random desktop setup token from Windows CSPRNG.".to_string());
  }
  Ok(())
}

#[cfg(unix)]
fn fill_random_bytes(buf: &mut [u8]) -> Result<(), String> {
  let mut file = std::fs::File::open("/dev/urandom")
    .map_err(|e| format!("Failed to open /dev/urandom for desktop setup token: {}", e))?;
  file
    .read_exact(buf)
    .map_err(|e| format!("Failed to read /dev/urandom for desktop setup token: {}", e))
}

fn generate_setup_token() -> Result<String, String> {
  let mut bytes = [0u8; 32];
  fill_random_bytes(&mut bytes)?;
  Ok(bytes.iter().map(|b| format!("{:02x}", b)).collect())
}

fn try_bind_port(bind_host: &str, port: u16) -> std::io::Result<u16> {
  let host = bind_host.trim().trim_matches(|c| c == '[' || c == ']');
  let addr_host = if host.is_empty() { "127.0.0.1" } else { host };
  let addrs: Vec<_> = (addr_host, port).to_socket_addrs()?.collect();
  if port == 0 {
    let mut last_err = None;
    for addr in addrs {
      match TcpListener::bind(addr) {
        Ok(listener) => return Ok(listener.local_addr()?.port()),
        Err(e) => last_err = Some(e),
      }
    }
    if let Some(e) = last_err {
      return Err(e);
    }
  } else {
    let mut last_err = None;
    let mut bound_port = None;
    for addr in addrs {
      match TcpListener::bind(addr) {
        Ok(listener) => {
          if bound_port.is_none() {
            bound_port = Some(listener.local_addr()?.port());
          }
        }
        Err(e) if matches!(e.kind(), ErrorKind::AddrInUse | ErrorKind::PermissionDenied) => return Err(e),
        Err(e) => last_err = Some(e),
      }
    }
    if let Some(p) = bound_port {
      return Ok(p);
    }
    if let Some(e) = last_err {
      return Err(e);
    }
  }
  Err(std::io::Error::new(ErrorKind::AddrNotAvailable, "no socket addresses resolved"))
}

fn resolve_listen_port_for(bind_host: &str, requested_port: u16, is_explicit: bool) -> Result<(u16, bool), String> {
  match try_bind_port(bind_host, requested_port) {
    Ok(port) => Ok((port, false)),
    Err(err) if matches!(err.kind(), ErrorKind::AddrInUse | ErrorKind::PermissionDenied) => {
      if is_explicit {
        return Err(format!(
          "Port {} is already in use or blocked ({}). Close the application using it or choose a different --port / QBT_PORT.",
          requested_port, err
        ));
      }
      for candidate in (DEFAULT_PORT + 1)..=FALLBACK_PORT_END {
        if let Ok(port) = try_bind_port(bind_host, candidate) {
          return Ok((port, true));
        }
      }
      if let Ok(port) = try_bind_port(bind_host, 0) {
        return Ok((port, true));
      }
      Err(format!(
        "Default port {} is unavailable ({}) and no fallback port could be bound.",
        DEFAULT_PORT, err
      ))
    }
    Err(_) => Ok((requested_port, false)),
  }
}

fn resolve_listen_port(args: &[String]) -> Result<(u16, bool), String> {
  let (requested_port, is_explicit) = parse_port_from_args(args);
  let bind_host = parse_host_from_args(args);
  resolve_listen_port_for(&bind_host, requested_port, is_explicit)
}

fn build_tray_menu<R: tauri::Runtime, M: tauri::Manager<R>>(app: &M, minimize_to_tray: bool, startup_enabled: bool) -> Result<tauri::menu::Menu<R>, tauri::Error> {
  let open_item = MenuItemBuilder::with_id("open", "Open").build(app)?;
  let restart_item = MenuItemBuilder::with_id("restart", "Restart Server").build(app)?;
  let minimize_item = CheckMenuItemBuilder::with_id("minimize_startup", "Minimize to Tray on Startup")
    .checked(minimize_to_tray)
    .build(app)?;
  let startup_item = CheckMenuItemBuilder::with_id("startup", "Start on System Startup")
    .checked(startup_enabled)
    .build(app)?;
  let quit_item = MenuItemBuilder::with_id("quit", "Quit").build(app)?;

  MenuBuilder::new(app)
    .items(&[&open_item, &restart_item, &minimize_item, &startup_item, &quit_item])
    .build()
}

fn get_binary_names() -> Vec<&'static str> {
  if cfg!(target_os = "windows") {
    vec!["qbit-manage.exe", "qbit-manage-windows-amd64.exe"]
  } else {
    vec![
      "qbit-manage",
      "qbit-manage-linux-amd64",
      "qbit-manage-linux-arm64",
      "qbit-manage-macos-x86_64",
      "qbit-manage-macos-arm64"
    ]
  }
}

fn find_binary_in_paths(paths: &[std::path::PathBuf], bin_names: &[&str]) -> Option<std::path::PathBuf> {
  for path in paths {
    for name in bin_names {
      let candidate = path.join(name);
      if candidate.exists() {
        return Some(candidate);
      }
    }
  }
  None
}

fn resolve_server_binary(app: &AppHandle) -> Option<std::path::PathBuf> {
  // Priority: 1) QBM_SERVER_PATH env override
  if let Ok(p) = std::env::var("QBM_SERVER_PATH") {
    let candidate = std::path::PathBuf::from(p);
    if candidate.exists() {
      return Some(candidate);
    }
  }

  let bin_names = get_binary_names();
  let mut search_paths = Vec::new();

  // Priority: 2) resource dir paths
  if let Ok(resource_dir) = app.path().resource_dir() {
    search_paths.push(resource_dir.join("bin"));
    search_paths.push(resource_dir);
  }

  // Priority: 3) executable dir and parent paths
  if let Ok(exe) = std::env::current_exe() {
    if let Some(exe_dir) = exe.parent() {
      search_paths.push(exe_dir.to_path_buf());
      search_paths.push(exe_dir.join(".."));
    }
  }

  find_binary_in_paths(&search_paths, &bin_names)
}

fn stop_server() {
  if let Some(server_process) = SERVER_STATE.lock().unwrap().take() {
    let mut child = server_process.child;
    let pid = child.id();

    // On Windows, terminate via Win32 APIs rather than spawning taskkill.exe,
    // which fails with 0xc0000142 (STATUS_DLL_INIT_FAILED) during OS shutdown.
    #[cfg(all(windows, feature = "winjob"))]
    {
      if let Some(ref job) = server_process.job {
        unsafe {
          use windows::Win32::System::JobObjects::TerminateJobObject;
          let _ = TerminateJobObject(job.as_raw(), 1);
        }
      } else {
        terminate_process_tree_windows(pid);
      }
    }

    #[cfg(all(windows, not(feature = "winjob")))]
    {
      terminate_process_tree_windows(pid);
    }

    // On Unix, try graceful shutdown first but with minimal delay
    #[cfg(unix)]
    {
      unsafe { libc::kill(pid as i32, libc::SIGTERM); }
      // Very brief wait for graceful shutdown
      std::thread::sleep(Duration::from_millis(GRACEFUL_SHUTDOWN_WAIT_MS));
      if child.try_wait().ok().flatten().is_none() {
        let _ = child.kill();
      }
    }

    // Brief wait to ensure process termination, but don't wait too long
    wait_for_process_exit(&mut child, Duration::from_millis(PROCESS_WAIT_TIMEOUT_MS));

    // Force kill if still running
    let _ = child.kill();
    let _ = child.wait();
  }
}

#[cfg(windows)]
fn terminate_process_tree_windows(root_pid: u32) {
  use std::collections::{HashSet, VecDeque};
  use windows::Win32::Foundation::CloseHandle;
  use windows::Win32::System::Diagnostics::ToolHelp::{
    CreateToolhelp32Snapshot, Process32FirstW, Process32NextW, PROCESSENTRY32W, TH32CS_SNAPPROCESS,
  };
  use windows::Win32::System::Threading::{OpenProcess, TerminateProcess, PROCESS_TERMINATE};

  let mut pids_to_kill = Vec::new();

  unsafe {
    if let Ok(snapshot) = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0) {
      let mut entries: Vec<(u32, u32)> = Vec::new();
      let mut entry = PROCESSENTRY32W::default();
      entry.dwSize = std::mem::size_of::<PROCESSENTRY32W>() as u32;

      if Process32FirstW(snapshot, &mut entry).is_ok() {
        loop {
          if entry.th32ProcessID != 0 {
            entries.push((entry.th32ProcessID, entry.th32ParentProcessID));
          }
          if Process32NextW(snapshot, &mut entry).is_err() {
            break;
          }
        }
      }
      let _ = CloseHandle(snapshot);

      let mut seen = HashSet::new();
      let mut queue = VecDeque::new();
      seen.insert(root_pid);
      queue.push_back(root_pid);

      while let Some(parent_pid) = queue.pop_front() {
        pids_to_kill.push(parent_pid);
        for &(child_pid, ppid) in &entries {
          if ppid == parent_pid && seen.insert(child_pid) {
            queue.push_back(child_pid);
          }
        }
      }
    } else {
      pids_to_kill.push(root_pid);
    }

    let current_pid = std::process::id();
    // Terminate descendants before the root process
    for target_pid in pids_to_kill.into_iter().rev() {
      if target_pid == 0 || target_pid == current_pid {
        continue;
      }
      if let Ok(handle) = OpenProcess(PROCESS_TERMINATE, false, target_pid) {
        let _ = TerminateProcess(handle, 1);
        let _ = CloseHandle(handle);
      }
    }
  }
}


fn cleanup_and_exit_with_app(app: &AppHandle) {
  *SHOULD_EXIT.lock().unwrap() = true;

  // Hide window immediately for instant visual feedback
  if let Some(win) = app.get_webview_window("main") {
    let _ = win.hide();
    // Also minimize to ensure it's completely hidden
    let _ = win.minimize();
  }

  let app_handle = app.clone();
  // Do cleanup in background thread so UI doesn't freeze, then ask Tauri to exit cleanly
  std::thread::spawn(move || {
    stop_server();
    app_handle.exit(0);
    std::thread::sleep(Duration::from_millis(500));
    std::process::exit(0);
  });
}


fn is_current_generation(expected: u64) -> bool {
  *STARTUP_GENERATION.lock().unwrap() == expected
}

fn next_startup_generation() -> u64 {
  let mut generation = STARTUP_GENERATION.lock().unwrap();
  *generation += 1;
  *generation
}

fn recent_server_logs() -> String {
  let logs = SERVER_LOGS.lock().unwrap();
  logs.iter().cloned().collect::<Vec<_>>().join("\n")
}

fn spawn_log_reader<R: Read + Send + 'static>(reader: R, app: AppHandle, stream_name: &'static str) {
  std::thread::spawn(move || {
    let buf = BufReader::new(reader);
    for line in buf.lines().flatten() {
      let trimmed = line.trim();
      if trimmed.is_empty() {
        continue;
      }
      {
        let mut logs = SERVER_LOGS.lock().unwrap();
        if logs.len() >= MAX_LOG_LINES {
          logs.pop_front();
        }
        logs.push_back(format!("[{}] {}", stream_name, trimmed));
      }
      if !SERVER_READY.load(Ordering::Relaxed) {
        let _ = app.emit("server-log", trimmed.to_string());
      }
    }
  });
}

async fn check_desktop_setup_required(client: &reqwest::Client, args: &[String], port: u16, setup_token: &str) -> bool {
  let url = build_desktop_setup_url_for_port(args, port);
  match client
    .get(&url)
    .header("X-QBM-Setup-Token", setup_token)
    .send()
    .await
  {
    Ok(resp) if resp.status().is_success() => resp
      .json::<serde_json::Value>()
      .await
      .ok()
      .and_then(|body| body.get("setup_required").and_then(|v| v.as_bool()))
      .unwrap_or(false),
    _ => false,
  }
}

async fn wait_until_ready(args: &[String], port: u16, generation: u64, setup_token: &str, timeout: Duration) -> ReadyOutcome {
  let client = match reqwest::Client::builder()
    .no_proxy()
    .timeout(Duration::from_secs(HTTP_PROBE_TIMEOUT_SECS))
    .build()
  {
    Ok(client) => client,
    Err(_) => return ReadyOutcome::TimedOut,
  };

  let health_url = build_health_url_for_port(args, port);
  let server_url = build_server_url_for_port(args, port);

  let start = std::time::Instant::now();
  while start.elapsed() < timeout {
    if !is_current_generation(generation) {
      return ReadyOutcome::Superseded;
    }

    let exited_code = {
      let mut guard = SERVER_STATE.lock().unwrap();
      if let Some(server_process) = guard.as_mut() {
        match server_process.child.try_wait() {
          Ok(Some(status)) => {
            let code = status.code();
            *guard = None;
            Some(code)
          }
          _ => None,
        }
      } else {
        Some(None)
      }
    };
    if let Some(code) = exited_code {
      sleep(Duration::from_millis(100)).await;
      return ReadyOutcome::ProcessExited(code);
    }

    if let Ok(resp) = client.get(&health_url).send().await {
      if resp.status().is_success() {
        if let Ok(body) = resp.json::<serde_json::Value>().await {
          let valid_health = body
            .get("status")
            .and_then(|s| s.as_str())
            .map(|st| matches!(st, "healthy" | "degraded" | "busy" | "unhealthy"))
            .unwrap_or(false);
          if valid_health {
            if let Ok(root_resp) = client.get(&server_url).send().await {
              let status = root_resp.status().as_u16();
              if status < 500 {
                let setup_required = check_desktop_setup_required(&client, args, port, setup_token).await;
                return ReadyOutcome::Ready { setup_required };
              }
              if status == 503 {
                return ReadyOutcome::AuthUnusable;
              }
            }
          }
        }
      }
    }

    sleep(Duration::from_millis(HTTP_POLL_INTERVAL_MS)).await;
  }
  ReadyOutcome::TimedOut
}

fn open_app_window(app: &AppHandle) {
  // Check if minimize to tray is enabled and respect it
  let minimize_to_tray = match MINIMIZE_TO_TRAY.lock() {
    Ok(guard) => *guard,
    Err(_) => {
      // If lock fails, load setting directly
      load_minimize_setting(app)
    }
  };

  // Only show window if minimize to tray is disabled, or if explicitly requested
  if !minimize_to_tray {
    if let Some(win) = app.get_webview_window("main") {
      let _ = win.show();
      let _ = win.set_focus();
    }
  }
}

fn force_open_app_window(app: &AppHandle) {
  // Force open window regardless of minimize to tray setting (for user-initiated actions)
  if let Some(win) = app.get_webview_window("main") {
    let _ = win.show();
    let _ = win.set_focus();
  }
}



fn redirect_to_server(app: &AppHandle, cfg: &AppConfig, port: u16, setup_token: Option<&str>) {
  let url = build_redirect_url_for_port(&cfg.args, port, setup_token);
  if let Some(win) = app.get_webview_window("main") {
    if let Ok(js_url) = serde_json::to_string(&url) {
      let _ = win.eval(&format!("window.location.replace({})", js_url));
    }
  }
}

fn start_server(app: &AppHandle, cfg: &AppConfig, setup_token: &str) -> Result<u16, String> {
  let mut guard = SERVER_STATE.lock().unwrap();

  // Check if server is already running and clean up if needed
  if let Some(server_process) = guard.as_mut() {
    match server_process.child.try_wait() {
      Ok(Some(_)) => {
        // Process has exited, clean up the old entry
        *guard = None;
      }
      Ok(None) => {
        // Process is still running, don't start another
        return Ok(*ACTIVE_PORT.lock().unwrap());
      }
      Err(_) => {
        // Error checking process status, assume it's dead and clean up
        *guard = None;
      }
    }
  }

  let (listen_port, used_fallback) = resolve_listen_port(&cfg.args)?;
  *ACTIVE_PORT.lock().unwrap() = listen_port;
  if used_fallback {
    let msg = format!("Port {} is in use; starting on port {}...", DEFAULT_PORT, listen_port);
    *LAST_STATUS_MESSAGE.lock().unwrap() = Some(msg.clone());
    let _ = app.emit("server-status", msg);
  }

  SERVER_LOGS.lock().unwrap().clear();

  let server_path = resolve_server_binary(app).unwrap_or_else(|| {
    // fall back to expecting binary on PATH
    std::path::PathBuf::from(get_fallback_binary_name())
  });

  // Create Windows Job Object if feature is enabled
  #[cfg(all(windows, feature = "winjob"))]
  let mut job = unsafe {
    use windows::Win32::Foundation::CloseHandle;
    use windows::Win32::System::JobObjects::*;

    match CreateJobObjectW(None, None) {
      Ok(raw_job) => {
        // Configure job to kill all processes when the job handle is closed
        let mut info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
          | JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION;

        if SetInformationJobObject(
          raw_job,
          JobObjectExtendedLimitInformation,
          &info as *const _ as *const _,
          std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
        ).is_ok() {
          Some(JobHandle(raw_job.0 as usize))
        } else {
          let _ = CloseHandle(raw_job);
          None
        }
      }
      Err(_) => None,
    }
  };

  // build command
  let mut cmd = Command::new(&server_path);

  // Forward documented QBT_* environment variables to the server process if present.
  // The child process inherits the parent's environment by default, but we set these explicitly
  // to ensure they are available in packaged contexts as well.
  let qbt_env_keys = [
    "QBT_HOST",
    "QBT_PORT",
    "QBT_BASE_URL",
    "QBT_RUN",
    "QBT_SCHEDULE",
    "QBT_STARTUP_DELAY",
    "QBT_CONFIG_DIR",
    "QBT_LOGFILE",
    "QBT_RECHECK",
    "QBT_CAT_UPDATE",
    "QBT_TAG_UPDATE",
    "QBT_REM_UNREGISTERED",
    "QBT_TAG_TRACKER_ERROR",
    "QBT_REM_ORPHANED",
    "QBT_TAG_NOHARDLINKS",
    "QBT_SHARE_LIMITS",
    "QBT_SKIP_CLEANUP",
    "QBT_DRY_RUN",
    "QBT_LOG_LEVEL",
    "QBT_LOG_SIZE",
    "QBT_LOG_COUNT",
    "QBT_DEBUG",
    "QBT_TRACE",
    "QBT_DIVIDER",
    "QBT_WIDTH",
    "QBT_SKIP_QB_VERSION_CHECK",
  ];
  for key in qbt_env_keys {
    if let Ok(val) = std::env::var(key) {
      cmd.env(key, val);
    }
  }

  // Desktop defaults:
  // - Force web server enabled for the Tauri app, regardless of inherited environment.
  cmd.env("QBT_WEB_SERVER", "true")
    .env("QBT_DESKTOP_APP", "true")  // Indicate running in desktop app to prevent browser opening
    .env("QBT_DESKTOP_SETUP_TOKEN", setup_token)
    .args(&cfg.args)  // Pass command-line arguments to the binary
    .stdin(Stdio::null())
    .stdout(Stdio::piped())
    .stderr(Stdio::piped());

  if used_fallback {
    cmd.env("QBT_PORT", listen_port.to_string());
  }

  // On Windows, make sure process does not open a console window
  #[cfg(target_os = "windows")]
  {
    use std::os::windows::process::CommandExt;
    cmd.creation_flags(CREATE_NO_WINDOW);
  }

  let mut child = cmd
    .spawn()
    .map_err(|e| format!("Failed to start server binary '{}': {}", server_path.display(), e))?;

  if let Some(stdout) = child.stdout.take() {
    spawn_log_reader(stdout, app.clone(), "stdout");
  }
  if let Some(stderr) = child.stderr.take() {
    spawn_log_reader(stderr, app.clone(), "stderr");
  }

  // Add process to job object on Windows
  #[cfg(all(windows, feature = "winjob"))]
  if let Some(ref job_handle) = job {
    unsafe {
      use windows::Win32::Foundation::CloseHandle;
      use windows::Win32::System::JobObjects::AssignProcessToJobObject;
      use windows::Win32::System::Threading::{OpenProcess, PROCESS_ALL_ACCESS};

      match OpenProcess(PROCESS_ALL_ACCESS, false, child.id()) {
        Ok(process_handle) => {
          let result = AssignProcessToJobObject(job_handle.as_raw(), process_handle);
          let _ = CloseHandle(process_handle);
          if let Err(e) = result {
            eprintln!("Failed to assign process to job object: {:?}", e);
            job = None;
          }
        }
        Err(e) => {
          eprintln!("Failed to open process handle for PID {}: {:?}", child.id(), e);
          job = None;
        }
      }
    }
  }

  *guard = Some(ServerProcess {
    child,
    #[cfg(all(windows, feature = "winjob"))]
    job,
  });
  Ok(listen_port)
}

fn emit_server_error(app: &AppHandle, message: String, details: String) {
  let payload = ServerErrorPayload { message, details };
  *LAST_STARTUP_ERROR.lock().unwrap() = Some(payload.clone());
  let _ = app.emit("server-error", payload);
}

async fn launch_and_wait(app: AppHandle, cfg: AppConfig, generation: u64, timeout: Duration) {
  if *SHOULD_EXIT.lock().unwrap() || !is_current_generation(generation) {
    return;
  }

  SERVER_READY.store(false, Ordering::Relaxed);
  *LAST_STATUS_MESSAGE.lock().unwrap() = None;
  *LAST_STARTUP_ERROR.lock().unwrap() = None;
  SERVER_LOGS.lock().unwrap().clear();
  let _ = app.emit("server-starting", ());

  let setup_token = match generate_setup_token() {
    Ok(token) => token,
    Err(err_msg) => {
      if !*SHOULD_EXIT.lock().unwrap() && is_current_generation(generation) {
        emit_server_error(&app, err_msg, recent_server_logs());
      }
      return;
    }
  };

  let port = match start_server(&app, &cfg, &setup_token) {
    Ok(p) => p,
    Err(err_msg) => {
      if !*SHOULD_EXIT.lock().unwrap() && is_current_generation(generation) {
        emit_server_error(&app, err_msg, recent_server_logs());
      }
      return;
    }
  };

  let outcome = wait_until_ready(&cfg.args, port, generation, &setup_token, timeout).await;
  if *SHOULD_EXIT.lock().unwrap() || !is_current_generation(generation) {
    return;
  }

  match outcome {
    ReadyOutcome::Ready { setup_required } => {
      SERVER_READY.store(true, Ordering::Relaxed);
      *LAST_STATUS_MESSAGE.lock().unwrap() = None;
      *LAST_STARTUP_ERROR.lock().unwrap() = None;
      redirect_to_server(&app, &cfg, port, if setup_required { Some(setup_token.as_str()) } else { None });
    }
    ReadyOutcome::Superseded => {}
    ReadyOutcome::ProcessExited(code) => {
      let code_desc = code.map_or_else(|| "unknown".to_string(), |c| c.to_string());
      emit_server_error(
        &app,
        format!("qBit Manage server exited unexpectedly (exit code: {}).", code_desc),
        recent_server_logs(),
      );
    }
    ReadyOutcome::AuthUnusable => {
      emit_server_error(
        &app,
        "Web server authentication settings (qbm_settings.yml) could not be loaded.".to_string(),
        recent_server_logs(),
      );
    }
    ReadyOutcome::TimedOut => {
      emit_server_error(
        &app,
        format!(
          "qBit Manage server did not respond on port {} within {} seconds.",
          port,
          timeout.as_secs()
        ),
        recent_server_logs(),
      );
    }
  }
}

#[tauri::command]
fn get_startup_state() -> StartupUiState {
  StartupUiState {
    status: LAST_STATUS_MESSAGE.lock().unwrap().clone(),
    error: LAST_STARTUP_ERROR.lock().unwrap().clone(),
  }
}

#[tauri::command]
fn retry_start_server(app: AppHandle) {
  let generation = next_startup_generation();
  let cfg = app_config(&app);
  let app_handle = app.clone();
  std::thread::spawn(move || {
    stop_server();
    std::thread::sleep(Duration::from_millis(PROCESS_WAIT_TIMEOUT_MS));
    tauri::async_runtime::spawn(async move {
      launch_and_wait(app_handle, cfg, generation, Duration::from_secs(SERVER_READY_TIMEOUT_SECS)).await;
    });
  });
}



pub fn run() {
  tauri::Builder::default()
    // Single instance should be first (per docs)
    .plugin(single_instance(|app, _argv, _cwd| {
      // Load the minimize setting directly in case it hasn't been loaded yet
      let minimize_to_tray = load_minimize_setting(app);
      if !minimize_to_tray {
        if let Some(win) = app.get_webview_window("main") {
          let _ = win.show();
          let _ = win.set_focus();
        }
      }
    }))
    .plugin(tauri_plugin_shell::init())
    .plugin(tauri_plugin_opener::init())
    .invoke_handler(tauri::generate_handler![get_startup_state, retry_start_server])
    .setup(|app| {
      let app_handle = app.handle().clone();

      // Load settings first before any window operations
      let minimize_to_tray = load_minimize_setting(&app_handle);
      *MINIMIZE_TO_TRAY.lock().unwrap() = minimize_to_tray;

      let startup_enabled = is_startup_enabled();
      *STARTUP_ENABLED.lock().unwrap() = startup_enabled;

      // Build tray menu (v2 API)
      let tray_menu = build_tray_menu(app, minimize_to_tray, startup_enabled)?;

      // Create tray icon with explicit icon and ID
      let _tray_icon = TrayIconBuilder::with_id("main")
        .menu(&tray_menu)
        .icon(app.default_window_icon().unwrap().clone())
        .on_tray_icon_event(|tray, event| {
          if let TrayIconEvent::Click {
            button: MouseButton::Left,
            button_state: MouseButtonState::Up,
            ..
          } = event {
            let app = tray.app_handle();
            force_open_app_window(app);
          }
        })
        .on_menu_event(|app, event| {
          match event.id().as_ref() {
            "open" => {
              force_open_app_window(app);
            }
            "restart" => {
              let generation = next_startup_generation();
              let cfg = app_config(app);
              let app_handle_restart = app.clone();

              // Stop and restart server in a background thread to avoid blocking the UI/tray thread
              std::thread::spawn(move || {
                stop_server();
                // Brief delay to ensure process cleanup
                std::thread::sleep(Duration::from_millis(PROCESS_WAIT_TIMEOUT_MS));
                tauri::async_runtime::spawn(async move {
                  launch_and_wait(app_handle_restart, cfg, generation, Duration::from_secs(SERVER_RESTART_TIMEOUT_SECS)).await;
                });
              });
            }
            "minimize_startup" => {
              let mut current = MINIMIZE_TO_TRAY.lock().unwrap();
              *current = !*current;
              let new_value = *current;
              drop(current); // Release the lock early

              save_minimize_setting(app, new_value);
              println!("Toggled minimize to tray setting to: {}", new_value);

              // Rebuild menu with updated checked state
              let startup_enabled = *STARTUP_ENABLED.lock().unwrap();

              if let Ok(tray_menu) = build_tray_menu(app, new_value, startup_enabled) {
                // Get all tray icons and update them
                let tray_icons = app.tray_by_id("main");
                if let Some(tray_icon) = tray_icons {
                  if let Err(e) = tray_icon.set_menu(Some(tray_menu)) {
                    eprintln!("Failed to update tray menu: {}", e);
                  } else {
                    println!("Successfully updated tray menu");
                  }
                } else {
                  eprintln!("Could not find tray icon to update menu");
                }
              } else {
                eprintln!("Failed to build tray menu");
              }
            }
            "startup" => {
              let mut current = STARTUP_ENABLED.lock().unwrap();
              *current = !*current;
              let new_value = *current;
              drop(current); // Release the lock early

              set_startup_enabled(new_value);
              println!("Toggled startup setting to: {}", new_value);

              // Rebuild menu with updated checked state
              let minimize_to_tray = *MINIMIZE_TO_TRAY.lock().unwrap();

              if let Ok(tray_menu) = build_tray_menu(app, minimize_to_tray, new_value) {
                // Get all tray icons and update them
                let tray_icons = app.tray_by_id("main");
                if let Some(tray_icon) = tray_icons {
                  if let Err(e) = tray_icon.set_menu(Some(tray_menu)) {
                    eprintln!("Failed to update tray menu: {}", e);
                  } else {
                    println!("Successfully updated tray menu");
                  }
                } else {
                  eprintln!("Could not find tray icon to update menu");
                }
              } else {
                eprintln!("Failed to build tray menu");
              }
            }
            "quit" => {
              cleanup_and_exit_with_app(app);
            }
            _ => {}
          }
        })
        .build(app)?;

      // Store the tray icon (no longer needed since we use ID-based lookup)
      // *TRAY_HANDLE.lock().unwrap() = Some(_tray_icon);

      // Intercept window close to hide instead (minimize to tray)
      if let Some(win) = app.get_webview_window("main") {
        let app_handle2 = app_handle.clone();
        win.on_window_event(move |e| {
          if let WindowEvent::CloseRequested { api, .. } = e {
            api.prevent_close();
            if let Some(w) = app_handle2.get_webview_window("main") {
              let _ = w.hide();
            }
          }
        });
      }

      // Show the window immediately with loading page (unless minimize to tray is enabled)
      if !minimize_to_tray {
        open_app_window(&app_handle);
      }

      // Start server automatically and redirect when ready
      let generation = next_startup_generation();
      let cfg = app_config(&app_handle);
      let app_handle3 = app_handle.clone();
      tauri::async_runtime::spawn(async move {
        launch_and_wait(app_handle3, cfg, generation, Duration::from_secs(SERVER_READY_TIMEOUT_SECS)).await;
      });

      Ok(())
    })
    .build(tauri::generate_context!())
    .expect("error while building tauri application")
    .run(move |_app, event| {
      match event {
        RunEvent::ExitRequested { .. } | RunEvent::Exit => {
          let mut should_exit = SHOULD_EXIT.lock().unwrap();
          if !*should_exit {
            *should_exit = true;
            drop(should_exit);
            stop_server();
          }
        }
        _ => {}
      }
    });
}

fn main() {
  run();
}

#[cfg(test)]
mod tests;
