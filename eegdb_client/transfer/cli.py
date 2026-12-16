"""Transfer subcommands for both supported source backends."""

from argparse import Namespace
import json

from .migrate import migrate_study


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
