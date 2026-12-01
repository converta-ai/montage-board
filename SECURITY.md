# Security policy

Please **do not open public issues for vulnerabilities.** Use GitHub's
"Report a vulnerability" (Security → Advisories) on this repository instead.

In scope: the service (`app/`, `static/`, `run.py`) —
auth bypass (agent keys, Access JWT, local session), path traversal outside MONTAGE_ROOT,
SSRF through "download by URL", status-transition bypass.

Out of scope: vulnerabilities in upstream projects (FastAPI, Vue, ffmpeg…) — report
those upstream; misconfiguration of your own tunnel or identity proxy.

We aim to acknowledge reports within 7 days.
