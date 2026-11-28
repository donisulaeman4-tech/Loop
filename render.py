#!/usr/bin/env python3
"""rain-looper — ubah klip hujan pendek jadi video/suara berjam-jam tanpa terlihat berulang.

VIDEO
  1. Klip dijadikan loop mulus (ujung dicampur halus dengan awal).
  2. Dibuat beberapa lapisan loop dengan panjang BILANGAN PRIMA (dalam frame), lalu
     ditumpuk. Pola gabungannya baru mengulang setelah KPK panjang-panjangnya
     (3 lapisan ~ 30+ jam), padahal tiap lapisan cuma beberapa detik.
SUARA
  Granular: potongan acak (grain) dari klip, disambung dengan crossfade
  berdaya konstan. Urutannya acak, jadi tidak ada periode yang bisa dikenali telinga.

Perintah: plan | part | audio | join
"""
import argparse
import json
import math
import os
import re
import subprocess
import sys
from pathlib import Path

SR = 48000  # sample rate audio


# ---------------------------------------------------------------- utilitas
def run(cmd, **kw):
    print("+", " ".join(str(c) for c in cmd), flush=True)
    return subprocess.run([str(c) for c in cmd], check=True, **kw)


def probe(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(path)],
        check=True, capture_output=True, text=True).stdout
    return json.loads(out)["streams"]


def count_frames(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0",
         "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0", str(path)],
        check=True, capture_output=True, text=True).stdout.strip()
    return int(out.split(",")[0])


def is_prime(n):
    if n < 2:
        return False
    for i in range(2, int(n ** 0.5) + 1):
        if n % i == 0:
            return False
    return True


def check_args(a):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", a.name):
        sys.exit("Nama output hanya boleh huruf, angka, - dan _ (maks 40).")
    for p in (a.input, a.audio):
        if p and (p.startswith("-") or ".." in Path(p).parts or os.path.isabs(p)):
            sys.exit(f"Path tidak valid: {p}")
    if not 0.005 <= a.hours <= 24:
        sys.exit("Durasi harus antara 0.005 dan 24 jam.")
    if a.fps not in (24, 25, 30, 50, 60):
        sys.exit("FPS harus 24, 25, 30, 50, atau 60.")
    if not 1 <= a.layers <= 3:
        sys.exit("Jumlah lapisan harus 1-3.")


def totals(a):
    total_frames = round(a.hours * 3600 * a.fps)
    part_frames = max(a.fps, round(a.part_minutes * 60 * a.fps))
    n_parts = math.ceil(total_frames / part_frames)
    return total_frames, part_frames, n_parts


# ---------------------------------------------------------------- persiapan video
def target_size(w, h, size):
    if size == "auto":
        s = min(1.0, 1920 / w, 1080 / h)
        W, H = int(w * s) // 2 * 2, int(h * s) // 2 * 2
        return f"scale={W}:{H}:flags=lanczos", W, H
    m = re.fullmatch(r"(\d{3,4})x(\d{3,4})", size)
    if not m:
        sys.exit("--size harus 'auto' atau WxH, contoh 1920x1080")
    W, H = int(m[1]) // 2 * 2, int(m[2]) // 2 * 2
    return (f"scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={W}:{H}"), W, H


def pick_lengths(D, fps, k):
    """Pilih k panjang loop (frame) berupa bilangan prima berbeda."""
    xfade_min = max(round(0.8 * fps), round(0.1 * D))
    hi = D - xfade_min
    for lo_ratio in (0.55, 0.45, 0.35):
        lo = math.ceil(lo_ratio * D)
        cands = [p for p in range(lo, hi + 1) if is_prime(p)]
        if len(cands) >= k:
            break
    if len(cands) < k:
        sys.exit(f"Klip terlalu pendek ({D} frame) untuk {k} lapisan. "
                 "Pakai klip lebih panjang atau kurangi lapisan.")
    if k == 1:
        return [cands[-1]]
    idx = [round(i * (len(cands) - 1) / (k - 1)) for i in range(k)]
    return [cands[i] for i in sorted(set(idx), reverse=True)] if len(set(idx)) == k \
        else cands[-k:][::-1]


def prep(a, wd):
    wd.mkdir(parents=True, exist_ok=True)
    v = next(s for s in probe(a.input) if s["codec_type"] == "video")
    scale, W, H = target_size(int(v["width"]), int(v["height"]), a.size)
    norm = wd / "norm.mkv"
    run(["ffmpeg", "-y", "-v", "error", "-i", a.input, "-an",
         "-vf", f"fps={a.fps},{scale},format=yuv420p",
         "-c:v", "ffv1", "-level", "3", norm])
    D = count_frames(norm)
    Ns = pick_lengths(D, a.fps, a.layers)
    for k, N in enumerate(Ns):
        T = D - N  # lebar crossfade (frame)
        fg = (
            "[0:v]split=3[s1][s2][s3];"
            f"[s1]trim=start_frame=0:end_frame={T},setpts=PTS-STARTPTS[a];"
            f"[s2]trim=start_frame={T}:end_frame={D - T},setpts=PTS-STARTPTS[b];"
            f"[s3]trim=start_frame={D - T}:end_frame={D},setpts=PTS-STARTPTS[c];"
            f"[c][a]blend=all_expr='A*(1-(N+1)/({T}+1))+B*((N+1)/({T}+1))'[x];"
            f"[b][x]concat=n=2:v=1:a=0,setpts=N/{a.fps}/TB[o]"
        )
        out = wd / f"loop{k}.mkv"
        run(["ffmpeg", "-y", "-v", "error", "-i", norm, "-filter_complex", fg,
             "-map", "[o]", "-r", a.fps, "-c:v", "ffv1", "-level", "3", out])
        got = count_frames(out)
        if got != N:
            sys.exit(f"Loop {k}: harusnya {N} frame, dapat {got}.")
    lcm = math.lcm(*Ns)
    meta = {"frames": D, "lengths": Ns, "w": W, "h": H,
            "lcm_frames": lcm, "lcm_hours": lcm / a.fps / 3600}
    (wd / "meta.json").write_text(json.dumps(meta))
    print(f"[info] klip {D} frame, loop {Ns}, pola gabungan baru mengulang setelah "
          f"{meta['lcm_hours']:.1f} jam", flush=True)
    return meta


def layer_graph(k, N, off):
    if off > 0:
        pre = (f"[{k}:v]split=2[k{k}a][k{k}b];"
               f"[k{k}a]trim=start_frame={off},setpts=PTS-STARTPTS[r{k}a];"
               f"[k{k}b]trim=end_frame={off},setpts=PTS-STARTPTS[r{k}b];"
               f"[r{k}a][r{k}b]concat=n=2:v=1:a=0[rot{k}];")
    else:
        pre = f"[{k}:v]null[rot{k}];"
    return pre + f"[rot{k}]loop=loop=-1:size={N}:start=0,setpts=N/FRAME_RATE/TB[L{k}];"


# ---------------------------------------------------------------- perintah
def cmd_plan(a):
    check_args(a)
    total, pf, n = totals(a)
    print(f"[info] {total} frame total, {n} bagian", file=sys.stderr)
    print(json.dumps(list(range(n))))


def cmd_part(a):
    check_args(a)
    total, pf, n_parts = totals(a)
    if not 0 <= a.index < n_parts:
        sys.exit(f"index {a.index} di luar 0..{n_parts - 1}")
    wd = Path(a.workdir) / f"prep{a.index}"
    meta = prep(a, wd)
    start = a.index * pf
    n = min(pf, total - start)
    Ns = meta["lengths"]

    cmd = ["ffmpeg", "-y", "-v", "error", "-stats", "-stats_period", "120"]
    graph = ""
    for k, N in enumerate(Ns):
        cmd += ["-i", wd / f"loop{k}.mkv"]
        graph += layer_graph(k, N, start % N)
    cur = "L0"
    for k in range(1, len(Ns)):
        if a.blend == "average":
            expr = f"A*{k / (k + 1):.7f}+B*{1 / (k + 1):.7f}"
            graph += f"[{cur}][L{k}]blend=all_expr='{expr}'[B{k}];"
        else:
            graph += f"[{cur}][L{k}]blend=all_mode={a.blend}[B{k}];"
        cur = f"B{k}"
    graph += f"[{cur}]format=yuv420p[v]"

    out = Path(a.out) / "parts" / f"part_{a.index:03d}.mp4"
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd += ["-filter_complex", graph, "-map", "[v]", "-frames:v", n, "-r", a.fps,
            "-c:v", "libx264", "-preset", a.preset, "-crf", a.crf]
    if a.maxrate > 0:
        cmd += ["-maxrate", f"{a.maxrate}k", "-bufsize", f"{2 * a.maxrate}k"]
    cmd += ["-pix_fmt", "yuv420p", "-g", 2 * a.fps, "-keyint_min", a.fps,
            "-sc_threshold", "0", "-bf", "2", "-an", out]
    run(cmd)
    print(f"[ok] {out} ({n} frame, mulai frame {start})")


def cmd_audio(a):
    import numpy as np
    check_args(a)
    src = a.audio or a.input
    if not any(s["codec_type"] == "audio" for s in probe(src)):
        print("[peringatan] Tidak ada audio di sumber; video dibuat tanpa suara.")
        return
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", src, "-vn", "-ac", "2", "-ar", str(SR),
         "-f", "f32le", "-"], check=True, capture_output=True).stdout
    x = np.frombuffer(raw, dtype="<f4").reshape(-1, 2)
    S = len(x)
    if S < SR:
        sys.exit("Audio sumber terlalu pendek (minimal 1 detik).")
    total_frames, _, _ = totals(a)
    total = round(total_frames / a.fps * SR)

    N = int(a.grain * SR)
    if S < 2.5 * N:
        N = int(S / 2.5)
    N -= N % 2
    hop = N // 2
    win = np.sin(np.pi * (np.arange(N) + 0.5) / N).astype(np.float32)[:, None]
    rng = np.random.default_rng(a.seed)
    max_start = S - N

    out = Path(a.out) / "audio.m4a"
    out.parent.mkdir(parents=True, exist_ok=True)
    enc = subprocess.Popen(
        ["ffmpeg", "-y", "-v", "error", "-f", "s16le", "-ar", str(SR), "-ac", "2",
         "-i", "-", "-c:a", "aac", "-b:a", f"{a.abitrate}k", str(out)],
        stdin=subprocess.PIPE)
    tail = np.zeros((hop, 2), dtype=np.float32)
    prev, written, first = -10 ** 9, 0, True
    while written < total:
        for _ in range(50):
            s = int(rng.integers(0, max_start + 1))
            if abs(s - prev) >= N // 2:
                break
        prev = s
        gain = 10 ** (rng.uniform(-a.jitter, a.jitter) / 20)
        g = x[s:s + N] * win * np.float32(gain)
        block = tail + g[:hop]
        tail = g[hop:]
        if first:  # buang blok pertama (fade-in dari nol)
            first = False
            continue
        block = block[: total - written]
        enc.stdin.write(np.clip(block * 32767, -32768, 32767).astype("<i2").tobytes())
        written += len(block)
    enc.stdin.close()
    if enc.wait() != 0:
        sys.exit("Encode audio gagal.")
    print(f"[ok] {out} ({total / SR / 3600:.2f} jam, {a.grain}s grain acak)")


def cmd_join(a):
    check_args(a)
    parts = sorted((Path(a.out) / "parts").glob("part_*.mp4"))
    _, _, n_parts = totals(a)
    if len(parts) != n_parts:
        sys.exit(f"Bagian video {len(parts)} dari {n_parts}; ada yang gagal.")
    lst = Path(a.workdir) / "list.txt"
    lst.parent.mkdir(parents=True, exist_ok=True)
    lst.write_text("".join(f"file '{p.resolve()}'\n" for p in parts))
    final_dir = Path(a.out) / "final"
    final_dir.mkdir(parents=True, exist_ok=True)
    final = final_dir / f"{a.name}.mp4"
    audio = Path(a.out) / "audio.m4a"
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", lst]
    if audio.exists():
        cmd += ["-i", audio, "-map", "0:v", "-map", "1:a"]
    cmd += ["-c", "copy", "-movflags", "+faststart", final]
    run(cmd)
    size = final.stat().st_size
    limit = a.limit_mib * 1024 * 1024
    print(f"[ok] {final} ({size / 1e9:.2f} GB)")
    if size > limit:  # batas aset GitHub Release = 2 GiB
        k = 0
        with open(final, "rb") as f:
            while True:
                k += 1
                left = limit
                with open(final_dir / f"{a.name}.mp4.part-{k:03d}", "wb") as o:
                    while left > 0:
                        chunk = f.read(min(64 * 1024 * 1024, left))
                        if not chunk:
                            break
                        o.write(chunk)
                        left -= len(chunk)
                if left > 0:  # file habis
                    if left == limit:  # bagian terakhir kosong
                        (final_dir / f"{a.name}.mp4.part-{k:03d}").unlink()
                        k -= 1
                    break
        final.unlink()
        print(f"[ok] dipecah jadi {k} bagian (gabungkan: cat {a.name}.mp4.part-* > {a.name}.mp4)")


# ---------------------------------------------------------------- CLI
def main():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--input", default="")
    common.add_argument("--audio", default="", help="file suara terpisah (opsional)")
    common.add_argument("--hours", type=float, default=8)
    common.add_argument("--fps", type=int, default=30)
    common.add_argument("--size", default="auto")
    common.add_argument("--layers", type=int, default=3)
    common.add_argument("--blend", choices=["lighten", "darken", "average"], default="lighten")
    common.add_argument("--crf", type=int, default=24)
    common.add_argument("--maxrate", type=int, default=2500, help="kbps, 0 = tanpa batas")
    common.add_argument("--preset", default="veryfast")
    common.add_argument("--part-minutes", type=float, default=60)
    common.add_argument("--grain", type=float, default=2.0, help="panjang grain suara (detik)")
    common.add_argument("--jitter", type=float, default=0.5, help="variasi volume grain (dB)")
    common.add_argument("--abitrate", type=int, default=128)
    common.add_argument("--seed", type=int, default=12345)
    common.add_argument("--name", default="rain")
    common.add_argument("--workdir", default="work")
    common.add_argument("--out", default="out")

    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("plan", parents=[common]).set_defaults(fn=cmd_plan)
    sp = sub.add_parser("part", parents=[common])
    sp.add_argument("--index", type=int, required=True)
    sp.set_defaults(fn=cmd_part)
    sub.add_parser("audio", parents=[common]).set_defaults(fn=cmd_audio)
    sj = sub.add_parser("join", parents=[common])
    sj.add_argument("--limit-mib", type=int, default=1900)
    sj.set_defaults(fn=cmd_join)

    a = p.parse_args()
    if a.cmd != "plan" and not a.input:
        sys.exit("--input wajib diisi")
    a.fn(a)


if __name__ == "__main__":
    main()
