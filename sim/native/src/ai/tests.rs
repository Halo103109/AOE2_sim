use super::*;

/// Words and strings for `(defrule (true) => (up-modify-goal 1 c:+ 2) (last ...))`.
fn sample(last: &[&str]) -> (Vec<i64>, Vec<u8>) {
    let mut names = vec!["", "skipped-goal-division", "true", "up-modify-goal", "1", "c:+", "2"];
    names.extend(last);
    let mut src = vec![1, 1, names.len() as i64];
    src.extend(names.iter().map(|s| s.len() as i64));
    src.extend([0, 0, 0, 0, 0]); // resolved, constants, no scripts, globals, functions
    src.extend([1, 1, 1, -3]); // one rule, one fact: (true)
    src.extend([2, 4, -4, -5, -6, -7]);
    src.push(last.len() as i64);
    src.extend((0..last.len() as i64).map(|i| -8 - i));
    (src, names.concat().into_bytes())
}

fn compile(last: &[&str]) -> u64 {
    let (src, blob) = sample(last);
    let mut handle = 0u64;
    let rc = unsafe { aoes_ai_compile(src.as_ptr(), src.len(), blob.as_ptr(), blob.len(), &mut handle, 1) };
    assert_eq!(rc, 1);
    handle
}

fn scan(handle: u64, left: i64, room: usize) -> (i32, Vec<i64>) {
    scan_head(handle, &[0i64, 0, 0, 0, 1, left, 1, 0], room)
}

fn scan_head(handle: u64, head: &[i64], room: usize) -> (i32, Vec<i64>) {
    let (goals, sn, disabled) = (vec![-1i32; 16_001], vec![0i32; 512], [0u8; 1]);
    let mut out = vec![-9i64; room];
    let none = std::ptr::null;
    let rc = unsafe {
        aoes_ai_scan(handle, head.as_ptr(), head.len(), goals.as_ptr(), goals.len(), sn.as_ptr(), sn.len(),
                     std::ptr::null(), 0, disabled.as_ptr(), 1, none(), 0, std::ptr::null(), 0, none(), 0,
                     out.as_mut_ptr(), room)
    };
    (rc, out)
}

#[test]
fn a_rule_runs_or_leaves_no_trace() {
    let done = compile(&["do-nothing"]);
    let (n, out) = scan(done, 10, 64);
    // Word 6 names the last command that ran: string 7, "do-nothing".
    assert_eq!(&out[..9], &[Stop::Done as i64, 1, 9, 0, 0, 0, 7, 1, 0]);
    assert_eq!(&out[9..n as usize], &[1, 2, 1, 1, 5, 1, 0, 6, 6, 2, 1, 3, 1, 7, 1]);

    let service = compile(&["train", "villager"]);
    let (n, out) = scan(service, 10, 64);
    assert_eq!((n, &out[..9]), (9, &[Stop::Foreign as i64, 0, 10, -1, 0, 0, 7, 0, 0][..]));

    let failing = compile(&["up-jump-rule", "-1000"]);
    let (n, out) = scan(failing, 10, 64);
    assert_eq!((n, out[0], out[2]), (9, Stop::Refused as i64, 10));
    assert_eq!(scan(done, 0, 64).1[0], Stop::Budget as i64);
    for h in [done, service, failing] {
        assert_eq!(aoes_ai_release(h), 1);
    }
}

#[test]
fn stale_handles_small_buffers_and_bad_streams_are_errors() {
    let h = compile(&["do-nothing"]);
    let (rc, out) = scan(h, 10, 5);
    assert_eq!((rc, out), (AOES_ERR_SPACE, vec![-9; 5]));
    assert_eq!(aoes_ai_release(h), 1);
    assert_eq!(aoes_ai_release(h), AOES_ERR);
    assert_eq!(scan(h, 10, 64).0, AOES_ERR);

    let (src, blob) = sample(&["do-nothing"]);
    for cut in 0..src.len() {
        assert!(program::decode(&src[..cut], &blob).is_none(), "accepted {cut} words");
    }
    // No single corrupt word may panic or read out of bounds.
    for at in 0..src.len() {
        for bad in [i64::MIN, -100, -1, 0, 1, 7, 1 << 40, i64::MAX] {
            let mut words = src.clone();
            words[at] = bad;
            let _ = program::decode(&words, &blob);
        }
    }
}

#[test]
fn every_entry_point_checks_its_buffers() {
    let (w, c) = ([1.0f64; 4], [1i64; 10]);
    let mut out = [0i64; 8];
    let run = |w: *const f64, nw, c: *const i64, nc, out: *mut i64, no| unsafe {
        aoes_ai_quotas(w, nw, c, nc, out, no)
    };
    let good = out.as_mut_ptr();
    assert!(run(w.as_ptr(), 4, c.as_ptr(), 10, good, 8) > 0);
    assert_eq!(run(std::ptr::null(), 4, c.as_ptr(), 10, good, 8), AOES_ERR);
    assert_eq!(run(w.as_ptr(), 3, c.as_ptr(), 10, good, 8), AOES_ERR);
    assert_eq!(run(w.as_ptr(), 4, c.as_ptr(), 10, c.as_ptr() as *mut i64, 8), AOES_ERR);
    assert_eq!(run(w.as_ptr(), 4, c.as_ptr(), 10, good, 2), AOES_ERR_SPACE);
    let nan = [f64::NAN; 6];
    let rc = unsafe { aoes_ai_targets(nan.as_ptr(), 6, std::ptr::null(), 0, good, 8) };
    assert_eq!(rc, AOES_ERR);
}

#[test]
fn spans_distinguish_whole_rules_mixed_rules_and_loops() {
    let done = compile(&["do-nothing"]);
    let mixed = compile(&["train", "villager"]);
    let looped = compile(&["up-jump-direct", "c:", "0"]);
    let mut out = [-9i64; 2];
    for (handle, expected) in [(done, 1), (mixed, -1), (looped, i64::from(i32::MAX))] {
        let rc = unsafe { aoes_ai_spans(handle, out.as_mut_ptr(), out.len()) };
        assert_eq!((rc, out), (1, [expected, -9]));
        assert_eq!(unsafe { aoes_ai_layout(handle, out.as_mut_ptr(), 1) }, 1);
        assert_eq!(out[0], 1);
        assert_eq!(unsafe { aoes_ai_spans(handle, out.as_mut_ptr(), 0) }, AOES_ERR_SPACE);
        assert_eq!(unsafe { aoes_ai_spans(handle, std::ptr::null_mut(), 1) }, AOES_ERR);
        assert_eq!(aoes_ai_release(handle), 1);
        assert_eq!(unsafe { aoes_ai_spans(handle, out.as_mut_ptr(), 1) }, AOES_ERR);
        assert_eq!(out, [1, -9]);
    }
}

#[test]
fn register_points_require_hosted_input() {
    let (mut words, blob) = sample(&["up-add-point", "3", "1", "c:", "2"]);
    for (version, stop) in [(1, Stop::Foreign), (2, Stop::Done)] {
        words[0] = version;
        let mut handle = 0;
        let rc = unsafe {
            aoes_ai_compile(words.as_ptr(), words.len(), blob.as_ptr(), blob.len(), &mut handle, 1)
        };
        assert_eq!(rc, 1);
        let (n, out) = if version == 2 {
            assert_eq!(scan(handle, 10, 64).0, AOES_ERR);
            for word in [-1, 2, 9, 16i64 << 28] {
                let (rc, untouched) = scan_head(handle, &[0, 0, 0, 0, 1, 10, 1, 0, word], 64);
                assert_eq!((rc, untouched), (AOES_ERR, vec![-9; 64]));
            }
            scan_head(handle, &[0, 0, 0, 0, 1, 10, 1, 0, 0xf3], 64)
        } else {
            scan(handle, 10, 64)
        };
        assert!(n >= 9);
        assert_eq!(out[0], stop as i64);
        assert_eq!(aoes_ai_release(handle), 1);
    }
    words[0] = 3;
    assert!(program::decode(&words, &blob).is_none());
}
