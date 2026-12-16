"""Transfer subcommands for both supported source backends."""

from argparse import Namespace
import json

from .migrate import migrate_study
from .selection import export_range


def register_commands(sub, client_factory):
    def migrate(args):
        options = vars(args).copy()
        options.update({k.removeprefix("target_"): v for k, v in vars(args).items()
                        if k.startswith("target_")})
        if options["backend"] == "tcp" and not options["http_url"]:
            options["http_url"] = f"https://{options['host']}:8080"
        with client_factory(args) as source, client_factory(Namespace(**options)) as target:
            result = migrate_study(source, target, args.study_id, args.manifest)
            print(json.dumps(result, ensure_ascii=False))

    p = sub.add_parser("migrate", help="Copy and verify a study, reusing the manifest on retry")
    p.add_argument("study_id")
    p.add_argument("--manifest", required=True, help="local JSON file retained after verification")
    p.add_argument("--target-backend", required=True, choices=["local", "tcp"])
    p.add_argument("--target-storage-path", default="")
    p.add_argument("--target-storage-library", default="")
    p.add_argument("--target-host", default="127.0.0.1")
    p.add_argument("--target-port", default=8081, type=int)
    p.add_argument("--target-database", default="default")
    p.add_argument("--target-http-url", default="")
    p.add_argument("--target-username", default="")
    p.add_argument("--target-password", default="")
    p.add_argument("--target-insecure-skip-tls-verify", action="store_true")
    p.set_defaults(func=migrate)

    def selected(args):
        time_us = args.start_us is not None
        if time_us != (args.end_us is not None):
            raise ValueError("use a matching pair of index or time bounds")
        with client_factory(args) as client:
            print(export_range(client, args.study_id, args.output,
                               start=args.start_us if time_us else args.start,
                               end=args.end_us if time_us else args.end,
                               time_us=time_us, channels=args.channels))

    p = sub.add_parser("export-range", help="Export a raw sample or relative time interval [start, end)")
    p.add_argument("study_id")
    p.add_argument("-o", "--output", required=True, help="NPZ (supports gaps), EDF, BDF or FIF path")
    p.add_argument("--channels", type=int, nargs="+", help="channel IDs in output order")
    for bound in ("start", "end"):
        bounds = p.add_mutually_exclusive_group(required=True)
        bounds.add_argument("--" + bound, type=int, help="sample index")
        bounds.add_argument("--" + bound + "-us", type=int, help="microseconds since recording start")
    p.set_defaults(func=selected)
