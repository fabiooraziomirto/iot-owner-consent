"""Lightning-rod plugin that generates a synthetic reading on the board and returns it verbatim
to the caller, for M34: measuring the cost of a cross-domain data retrieve after a federated
lease. No board private key is used or exposed -- this plugin only reads/generates local data,
it never signs a blockchain transaction (unlike federation_consent_manifest/federated_onboarding).

The caller must pass a `nonce` (unique per invocation): it is echoed back verbatim in the
reading so the caller can verify, from the PluginCall response alone, that the data really came
from this board for this specific call and not from a stub/cached value.
"""

import json
import os
import random
import time

from iotronic_lightningrod.modules.plugins import Plugin
from oslo_log import log as logging

LOG = logging.getLogger(__name__)


class Worker(Plugin.Plugin):
    def __init__(self, uuid, name, q_result=None, params=None):
        super(Worker, self).__init__(uuid, name, q_result, params)

    def run(self):
        try:
            result = self._request()
            LOG.info(result)
            if self.q_result is not None:
                self.q_result.put(result)
        except Exception as exc:  # PluginCall must always return an outcome to IoTronic.
            LOG.error("Cross-domain retrieve plugin failed: " + str(exc))
            if self.q_result is not None:
                self.q_result.put("ERROR: " + str(exc))

    def _request(self):
        params = self.params or {}
        nonce = params["nonce"]  # required: no silent default, a missing nonce is a caller bug.
        device_id = params.get("device_id", os.environ.get("HOSTNAME", "unknown"))
        now = time.time()
        reading = {
            "device_id": device_id,
            "timestamp_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
            "timestamp_epoch": now,
            "value": random.uniform(0.0, 100.0),
            "nonce": nonce,
        }
        return "SUCCESS: " + json.dumps(reading)
