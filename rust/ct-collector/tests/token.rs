//! TokenWatch (proactive restart onto a refreshed store token) and the store's read-only contract.
//! Fake tokens in temporary directories only.

use std::path::PathBuf;

use ct_collector::token::{fingerprint, load_access_token, read_store, store_path, ReadErr, TokenWatch};

const ACC: i64 = 48449283;

struct Dir(PathBuf);

impl Drop for Dir {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

fn tmpdir(tag: &str) -> Dir {
    let d = std::env::temp_dir().join(format!("ctc-token-test-{}-{}", tag, std::process::id()));
    let _ = std::fs::remove_dir_all(&d);
    std::fs::create_dir_all(d.join("accounts")).unwrap();
    Dir(d)
}

fn write_store(dir: &Dir, token: &str, obtained: f64, expires_in: f64) -> PathBuf {
    let p = store_path(dir.0.to_str().unwrap(), ACC);
    let body = serde_json::json!({"accessToken": token, "refreshToken": "never-used", "expiresIn": expires_in, "obtained_at_epoch": obtained, "account_id": ACC});
    std::fs::write(&p, body.to_string()).unwrap();
    p
}

fn env_for(dir: &Dir) -> impl Fn(&str) -> Option<String> {
    let d = dir.0.to_str().unwrap().to_string();
    move |k: &str| if k == "TOKEN_DIR" { Some(d.clone()) } else { None }
}

#[test]
fn restarts_once_when_the_token_in_use_nears_expiry_and_the_store_has_a_fresher_one() {
    let dir = tmpdir("restart");
    let now = 1_800_000_000.0;
    let p = write_store(&dir, "fake-old", now - 1000.0, 1000.0 + 7200.0); // expires now + 2 h
    let env = env_for(&dir);
    let tok = load_access_token(ACC, "demo", &env, now, 0.0).unwrap();
    assert_eq!(tok.source, "store");
    assert_eq!(tok.fingerprint, fingerprint("fake-old"));
    let mut w = TokenWatch::new(tok, ACC, p.clone());
    assert_eq!(w.check(now), None); // 2 h left: nothing to do
    write_store(&dir, "fake-new", now, 2_628_000.0);
    assert_eq!(w.check(now), None); // newer token announced, but 2 h left
    let r = w.check(now + 3700.0).expect("restart"); // < 1 h left
    assert!(r.starts_with(&format!("access token {} expires in 58 min; restarting onto the refreshed store token {}", fingerprint("fake-old"), fingerprint("fake-new"))), "{}", r);
    assert_eq!(w.check(now + 3800.0), None); // only once
}

#[test]
fn no_restart_when_the_store_holds_the_same_or_an_equally_stale_token() {
    let dir = tmpdir("stale");
    let now = 1_800_000_000.0;
    let p = write_store(&dir, "fake-a", now - 100.0, 100.0 + 600.0); // 10 min left
    let env = env_for(&dir);
    let mut w = TokenWatch::new(load_access_token(ACC, "demo", &env, now, 0.0).unwrap(), ACC, p.clone());
    assert_eq!(w.check(now), None); // same token: only an error line
    write_store(&dir, "fake-b", now - 100.0, 100.0 + 900.0); // newer but also < 1 h
    assert_eq!(w.check(now), None);
    std::fs::remove_file(&p).unwrap();
    assert_eq!(w.check(now), None); // store gone: nothing
    w.explain_rejection();
}

#[test]
fn a_writer_holding_the_lock_makes_the_start_fail_and_the_watch_skip() {
    let dir = tmpdir("lock");
    let p = write_store(&dir, "fake", 1.0, 1e10);
    let lock = std::fs::File::create(format!("{}.lock", p.display())).unwrap();
    lock.lock().unwrap(); // exclusive, like admin_app/account_tokens.py
    assert!(matches!(read_store(&p, ACC, 0.3), Err(ReadErr::Busy)));
    let env = env_for(&dir);
    let e = load_access_token(ACC, "demo", &env, 0.0, 0.3).unwrap_err();
    assert!(e.ends_with("is locked by a writer for more than 0.3 s (refresh in progress?)"), "{}", e);
    lock.unlock().unwrap();
    assert!(read_store(&p, ACC, 0.0).is_ok());
}

#[test]
fn reading_never_creates_or_modifies_anything() {
    let dir = tmpdir("ro");
    let p = write_store(&dir, "fake", 1.0, 1e10);
    let before = std::fs::read(&p).unwrap();
    let mtime = std::fs::metadata(&p).unwrap().modified().unwrap();
    let env = env_for(&dir);
    load_access_token(ACC, "demo", &env, 0.0, 0.0).unwrap();
    let mut w = TokenWatch::new(load_access_token(ACC, "demo", &env, 0.0, 0.0).unwrap(), ACC, p.clone());
    w.check(1e10);
    let names: Vec<String> = std::fs::read_dir(dir.0.join("accounts")).unwrap().map(|e| e.unwrap().file_name().into_string().unwrap()).collect();
    assert_eq!(names, vec![format!("{}.json", ACC)]); // no lock file created
    assert_eq!(std::fs::read(&p).unwrap(), before);
    assert_eq!(std::fs::metadata(&p).unwrap().modified().unwrap(), mtime);
}

#[test]
fn the_token_value_never_appears_in_debug_output() {
    let dir = tmpdir("debug");
    write_store(&dir, "fake-secret-value", 1.0, 1e10);
    let env = env_for(&dir);
    let t = load_access_token(ACC, "demo", &env, 0.0, 0.0).unwrap();
    assert!(!format!("{:?}", t).contains("fake-secret-value"));
    assert_eq!(t.value(), "fake-secret-value");
}
