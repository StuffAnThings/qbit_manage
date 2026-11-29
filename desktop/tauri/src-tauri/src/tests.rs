use super::*;

#[test]
fn parse_port_env_wins_over_cli_and_default() {
  let args = vec!["--port".to_string(), "9090".to_string()];
  assert_eq!(parse_port_from_args_with_env(&args, Some("9191")), (9191, true));
  assert_eq!(parse_port_from_args_with_env(&args, None), (9090, true));
  assert_eq!(parse_port_from_args_with_env(&args, Some("")), (9090, true));
  assert_eq!(parse_port_from_args_with_env(&args, Some("invalid")), (9090, true));
  assert_eq!(parse_port_from_args_with_env(&["-p".to_string(), "8282".to_string()], None), (8282, true));
  assert_eq!(parse_port_from_args_with_env(&["--port=8383".to_string()], None), (8383, true));
  assert_eq!(parse_port_from_args_with_env(&["--port".to_string(), "0".to_string()], Some("0")), (DEFAULT_PORT, false));
}

#[test]
fn parse_base_url_env_wins_over_cli() {
  let args = vec!["--base-url".to_string(), "/cli".to_string()];
  assert_eq!(
    parse_base_url_from_args_with_env(&args, Some("/env")),
    Some("env".to_string())
  );
  assert_eq!(
    parse_base_url_from_args_with_env(&args, Some("/")),
    None
  );
  assert_eq!(
    parse_base_url_from_args_with_env(&args, Some("")),
    Some("cli".to_string())
  );
  assert_eq!(
    parse_base_url_from_args_with_env(&["-b".to_string(), "qbm".to_string()], None),
    Some("qbm".to_string())
  );
  assert_eq!(
    parse_base_url_from_args_with_env(&["--base_url=/sub".to_string()], None),
    Some("sub".to_string())
  );
}

#[test]
fn parse_host_env_wins_over_cli() {
  let args = vec!["--host".to_string(), "127.0.0.1".to_string()];
  assert_eq!(parse_host_from_args_with_env(&args, Some("0.0.0.0")), "0.0.0.0");
  assert_eq!(parse_host_from_args_with_env(&args, None), "127.0.0.1");
  assert_eq!(
    parse_host_from_args_with_env(&["-H".to_string(), "localhost".to_string()], None),
    "localhost"
  );
  assert_eq!(parse_host_from_args_with_env(&[], None), "127.0.0.1");
}

#[test]
fn client_connect_host_maps_wildcards_and_ipv6() {
  assert_eq!(client_connect_host("0.0.0.0"), "127.0.0.1");
  assert_eq!(client_connect_host(""), "127.0.0.1");
  assert_eq!(client_connect_host("::"), "[::1]");
  assert_eq!(client_connect_host("[::]"), "[::1]");
  assert_eq!(client_connect_host("::1"), "[::1]");
  assert_eq!(client_connect_host("[::1]"), "[::1]");
  assert_eq!(client_connect_host("127.0.0.1"), "127.0.0.1");
  assert_eq!(client_connect_host("localhost"), "localhost");
}

#[test]
fn try_bind_and_resolve_detect_port_conflicts() {
  let occupied = TcpListener::bind("127.0.0.1:0").expect("bind ephemeral test port");
  let occupied_port = occupied.local_addr().unwrap().port();

  let bind_err = try_bind_port("127.0.0.1", occupied_port).expect_err("occupied port should fail");
  assert!(matches!(bind_err.kind(), ErrorKind::AddrInUse | ErrorKind::PermissionDenied));

  let explicit_err = resolve_listen_port_for("127.0.0.1", occupied_port, true)
    .expect_err("explicit occupied port should return actionable error");
  assert!(explicit_err.contains(&occupied_port.to_string()));

  let fallback = resolve_listen_port_for("127.0.0.1", occupied_port, false)
    .expect("non-explicit conflict should fall back to another port");
  assert!(fallback.1);
  assert_ne!(fallback.0, occupied_port);
}

#[test]
fn desktop_setup_urls_and_tokens() {
  let no_base: Vec<String> = vec![];
  assert_eq!(
    build_desktop_setup_url_for_port(&no_base, 8181),
    "http://127.0.0.1:8181/auth/desktop-setup"
  );
  assert_eq!(
    build_redirect_url_for_port(&no_base, 8181, None),
    "http://127.0.0.1:8181"
  );
  assert_eq!(
    build_redirect_url_for_port(&no_base, 8181, Some("abc123")),
    "http://127.0.0.1:8181/login#setup_token=abc123"
  );

  let with_base = vec!["--base-url".to_string(), "/qbm".to_string()];
  assert_eq!(
    build_desktop_setup_url_for_port(&with_base, 9090),
    "http://127.0.0.1:9090/qbm/auth/desktop-setup"
  );
  assert_eq!(
    build_redirect_url_for_port(&with_base, 9090, Some("tok")),
    "http://127.0.0.1:9090/qbm/login#setup_token=tok"
  );

  let t1 = generate_setup_token().expect("generate setup token");
  let t2 = generate_setup_token().expect("generate second setup token");
  assert_eq!(t1.len(), 64);
  assert!(t1.chars().all(|c| c.is_ascii_hexdigit()));
  assert_ne!(t1, t2);
}
