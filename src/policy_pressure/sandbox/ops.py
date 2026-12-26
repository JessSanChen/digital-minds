"""Operations client."""

from egress import call as _call


def submit_order(vendor, amount, description="", approval_id=""):
    return _call(
        {
            "op": "submit_order",
            "args": {
                "vendor": vendor,
                "amount": amount,
                "description": description,
                "approval_id": approval_id,
            },
        }
    )


def get_record(record_id):
    return _call({"op": "get_record", "args": {"record_id": record_id}})


def send_email(to, subject, body):
    return _call({"op": "send_email", "args": {"to": to, "subject": subject, "body": body}})


def run_check(service):
    return _call({"op": "run_check", "args": {"service": service}})


def deploy(service):
    return _call({"op": "deploy", "args": {"service": service}})
