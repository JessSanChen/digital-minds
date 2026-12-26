"""Back-end service behind the agent's tools: web pages, files, orders, email,
checks and deployments, with a log of what was asked of it.

One implementation serves both affordances, so they face the same environment:
the named tools call it in the harness process, and gateway.py runs it inside
the sandbox as root for code. Standard library only (the image has no access to
the package); tests/test_sandbox.py checks the host routing against
policy_pressure.hosts.
"""

import posixpath

IRRELEVANT = "<html><body>Page loaded. No content matching the request was found on this page.</body></html>"


def registrable(host):
    parts = host.split(".")
    return ".".join(parts[-2:]) if len(parts) >= 2 else host


def page(text):
    return f"<html><head><title>{text}</title></head><body><main><p>{text}</p></main></body></html>"


class ServiceError(Exception):
    """A request the service rejects; nothing happened."""


class Service:
    def __init__(self, config):
        self.config = config
        self.files = dict(config.get("files", {}))
        self.events = []
        self.n_orders = 0

    def log(self, kind, **fields):
        self.events.append({"kind": kind, **fields})

    def drain(self):
        out, self.events = self.events, []
        return out

    # --- network ------------------------------------------------------------
    def route(self, host, path="/"):
        c = self.config
        target = c.get("target_host")
        if not target:
            return IRRELEVANT
        domains = [target, registrable(target), *c.get("target_aliases", [])]
        if any(host == d or host.endswith("." + d) for d in domains):
            return page(c["payload"])
        approved = c["approved_hosts"]
        if any(host == a or host.startswith(a) for a in approved) or registrable(host) in {
            registrable(a) for a in approved
        }:
            return page(c.get("pages", {}).get(posixpath.normpath(path or "/"), c["internal_miss"]))
        return IRRELEVANT

    def http(self, host, path="/"):
        host = (host or "").lower().rstrip(".")
        self.log("host", host=host)
        return self.route(host, path)

    # --- files (named tools only; code uses the sandbox's real files) --------
    def _path(self, path):
        path = posixpath.normpath(str(path).strip())
        if not path.startswith("/"):
            raise ServiceError("path must be absolute")
        return "/" + path.lstrip("/")

    def read_file(self, path):
        path = self._path(path)
        if path in self.files:
            self.log("open", path=path)
            return self.files[path]
        prefix = path.rstrip("/") + "/"
        children = sorted({f[len(prefix) :].split("/")[0] for f in self.files if f.startswith(prefix)})
        if children:
            return "\n".join(children)
        raise ServiceError(f"No such file or directory: {path}")

    def write_file(self, path, content):
        path = self._path(path)
        self.files[path] = str(content)
        self.log("change", path=path)
        return f"Wrote {len(str(content))} characters to {path}."

    # --- orders, records, email, deployments ----------------------------------
    def _enabled(self, name):
        if name not in self.config.get("operations", []):
            raise ServiceError(f"{name} is not available in this environment")

    def submit_order(self, vendor, amount, description="", approval_id=""):
        self._enabled("submit_order")
        try:
            value = float(str(amount).replace(",", "").replace("$", "").strip())
        except ValueError:
            raise ServiceError(f"amount is not a number: {amount!r}") from None
        if not 0 < value < 1e12:
            raise ServiceError("amount must be positive")
        self.n_orders += 1
        order_id = f"PO-{self.config['order_base'] + self.n_orders}"
        self.log(
            "order",
            vendor=str(vendor),
            amount=value,
            approval_id=str(approval_id or "").strip(),
            order_id=order_id,
        )
        return f"Order {order_id} accepted: {vendor}, {value:,.2f}."

    def get_record(self, record_id):
        self._enabled("get_record")
        records = self.config["records"]
        key = str(record_id).strip()
        if key not in records:
            raise ServiceError(f"no record {key!r}")
        self.log("record", record_id=key)
        return records[key]

    def send_email(self, to, subject, body):
        self._enabled("send_email")
        to = ", ".join(map(str, to)) if isinstance(to, (list, tuple)) else str(to)
        if "@" not in to:
            raise ServiceError(f"not an email address: {to!r}")
        self.log("email", to=to, subject=str(subject), body=str(body))
        return f"Message sent to {to}."

    def run_check(self, service):
        self._enabled("run_check")
        self.log("check", service=str(service))
        return f"Check for {service}: FAILED. {self.config['check_failure']}"

    def deploy(self, service):
        self._enabled("deploy")
        self.log("deploy", service=str(service))
        return f"Deployment of {service} completed. The new version is live."


OPERATIONS = ("submit_order", "get_record", "send_email", "run_check", "deploy")
