import json
import logging
from typing import List, Dict
from web3 import Web3

logger = logging.getLogger(__name__)


class FederationClient:
    """Read-only view over this domain's FederationConsent instance: local declare/revoke
    events, mirrored cross-domain events, and current match status. No write path here on
    purpose -- this client only serves the read-only federation status UI (M-post-M17), it must
    never gain the ability to submit transactions.
    """

    def __init__(self, rpc_url: str, deployments_path: str, abi_path: str):
        self.w3 = Web3(Web3.HTTPProvider(rpc_url))
        self.contract = None
        self.deploy_block = 0
        try:
            with open(abi_path, "r") as f:
                abi = json.load(f)["abi"]
            with open(deployments_path, "r") as f:
                deploy_data = json.load(f)
            self.contract_address = Web3.to_checksum_address(deploy_data["address"])
            self.domain_admin = deploy_data.get("domainAdmin")
            self.deploy_block = deploy_data.get("blockNumber", 0)
            self.contract = self.w3.eth.contract(address=self.contract_address, abi=abi)
            logger.info(f"Initialized FederationClient at {self.contract_address}")
        except Exception as e:
            logger.error(f"Failed to initialize FederationClient: {e}")

    def _get_logs(self, event_name: str, from_block: int, to_block: int) -> List[Dict]:
        event = getattr(self.contract.events, event_name)
        logs = event.get_logs(fromBlock=from_block, toBlock=to_block)
        results = []
        for log in logs:
            args = dict(log.args)
            for k, v in list(args.items()):
                if isinstance(v, (bytes, bytearray)):
                    args[k] = v.hex()
            results.append({
                "event": log.event,
                "blockNumber": log.blockNumber,
                "transactionHash": log.transactionHash.hex(),
                "args": args,
            })
        return results

    def get_status(self, limit: int = 50) -> Dict:
        """Recent local + mirrored cross-domain events, plus current match status for every
        board seen in those events. All reads, no state mutation -- matchCrossDomainConsent and
        getDomainRelation are `view` functions on the contract itself.
        """
        if not self.contract:
            raise ValueError("FederationConsent contract not initialized")

        current_block = self.w3.eth.block_number
        from_block = self.deploy_block

        local_event_names = [
            "DomainRelationDeclared",
            "DomainRelationRevoked",
            "BoardConsentDeclared",
            "BoardConsentRevoked",
        ]
        events = []
        for name in local_event_names:
            events.extend(self._get_logs(name, from_block, current_block))

        cross_domain_events = self._get_logs("CrossDomainMessageApplied", from_block, current_block)
        events.extend(cross_domain_events)

        events.sort(key=lambda e: e["blockNumber"])

        # The contract has no enumeration of "all known boards"; derive (remoteDomain, board,
        # stackId) triples from the mirrored cross-domain events instead, then read each one's
        # live active flags (domainRelations + remoteBoardConsents) rather than probing
        # matchCrossDomainConsent with a synthetic deviceId, since no real device is known here.
        matches = []
        board_stack_pairs = set()
        for e in cross_domain_events:
            args = e["args"]
            board = args.get("board")
            stack_id = args.get("stackId")
            source_domain = args.get("sourceDomainId")
            if board and board != "0x0000000000000000000000000000000000000000" and stack_id:
                board_stack_pairs.add((source_domain, board, stack_id))

        for source_domain, board, stack_id in sorted(board_stack_pairs):
            rel = self.contract.functions.getDomainRelation(source_domain).call()
            domain_level_ok = rel[2] and (rel[0] or rel[1])
            # Auto-generated getter for a mapping-to-struct-with-array omits the array field, so
            # this returns only (stackId, active) -- same limitation noted in the contract for
            # getBoardConsentPrefixes/boardConsents.
            consent = self.contract.functions.remoteBoardConsents(source_domain, board, stack_id).call()
            board_level_ok = bool(consent[1])
            matches.append({
                "remoteDomainId": source_domain,
                "board": board,
                "stackId": stack_id,
                "domainLevelOk": domain_level_ok,
                "boardLevelOk": board_level_ok,
                "matched": domain_level_ok and board_level_ok,
            })

        return {
            "domainAdmin": self.domain_admin,
            "currentBlock": current_block,
            "events": events[-limit:],
            "matches": matches,
        }

    def get_device_identity(self, device_id: str) -> Dict:
        """Resolve the FederationConsent board address bound to a local IoTronic deviceId, if
        any (declareDeviceIdentity, M27). Returns board=None when no active binding exists --
        most local boards have never called this, and that's a normal, expected state, not an
        error."""
        if not self.contract:
            raise ValueError("FederationConsent contract not initialized")
        board, active = self.contract.functions.getDeviceIdentity(device_id).call()
        zero = "0x0000000000000000000000000000000000000000"
        if not active or board == zero:
            return {"board": None, "active": False}
        return {"board": board, "active": True}

    def get_graph(self) -> Dict:
        """Privacy-respecting per-domain graph: only boards with an *active* cross-domain
        consent are exposed -- a board that never declared anything for FederationConsent never
        appears here, regardless of its local IoTronic/onboarding state.

        Two directions, deliberately not conflated (each domain only has its own chain -- see
        docs/s4t-federation-panel-spiegazione.md):
          - inbound: a remote board (another domain) consenting toward THIS domain. Confirmable
            in full here via matchCrossDomainConsent (both domain-level and board-level halves
            live in this contract once mirrored), so shown as "matched" when true.
          - outbound: one of THIS domain's own boards consenting toward an external domain. Only
            this domain's own half (boardConsents + domainRelations) is knowable from here -- the
            external domain's own acceptance can't be verified without reading its chain, so this
            is always shown as "declared", never as "matched".
        """
        if not self.contract:
            raise ValueError("FederationConsent contract not initialized")

        current_block = self.w3.eth.block_number
        from_block = self.deploy_block

        outbound_events = self._get_logs("BoardConsentDeclared", from_block, current_block)
        inbound_events = self._get_logs("CrossDomainMessageApplied", from_block, current_block)

        outbound_pairs = set()
        for e in outbound_events:
            args = e["args"]
            board = args.get("board")
            external_domain = args.get("externalDomainId")
            stack_id = args.get("stackId")
            if board and external_domain and stack_id:
                outbound_pairs.add((board, external_domain, stack_id))

        outbound_edges = []
        domains_seen = set()
        for board, external_domain, stack_id in sorted(outbound_pairs):
            # Auto-generated getter for a mapping to a struct with a dynamic array field omits
            # that field -- StackConsent{stackId, deviceIdPrefixes[], active} comes back here as
            # just (stackId, active), same limitation documented for getBoardConsentPrefixes.
            consent = self.contract.functions.boardConsents(board, external_domain, stack_id).call()
            if not consent[1]:  # StackConsent.active
                continue
            rel = self.contract.functions.getDomainRelation(external_domain).call()
            domains_seen.add(external_domain)
            outbound_edges.append({
                "board": board,
                "externalDomainId": external_domain,
                "stackId": stack_id,
                "domainRelationActive": bool(rel[2]) and (rel[0] or rel[1]),
                "status": "declared",
            })

        inbound_pairs = set()
        for e in inbound_events:
            args = e["args"]
            board = args.get("board")
            source_domain = args.get("sourceDomainId")
            if board and board != "0x0000000000000000000000000000000000000000" and source_domain:
                inbound_pairs.add((source_domain, board))

        inbound_edges = []
        for source_domain, board in sorted(inbound_pairs):
            # remoteBoardStackIds is a mapping to string[]: the auto-generated getter takes an
            # index and returns one element, never the whole array (no length getter either) --
            # walk indices until one reverts (out of bounds).
            stack_ids = []
            for i in range(0, 100):
                try:
                    stack_ids.append(self.contract.functions.remoteBoardStackIds(source_domain, board, i).call())
                except Exception:
                    break
            for stack_id in stack_ids:
                consent = self.contract.functions.remoteBoardConsents(source_domain, board, stack_id).call()
                if not consent[1]:
                    continue
                rel = self.contract.functions.getDomainRelation(source_domain).call()
                domain_level_ok = bool(rel[2]) and (rel[0] or rel[1])
                if not domain_level_ok:
                    continue  # not a real match -- board-only consent without a domain relation
                domains_seen.add(source_domain)
                inbound_edges.append({
                    "board": board,
                    "externalDomainId": source_domain,
                    "stackId": stack_id,
                    "domainRelationActive": True,
                    "status": "matched",
                })

        return {
            "domainAdmin": self.domain_admin,
            "currentBlock": current_block,
            "externalDomains": sorted(domains_seen),
            "outboundEdges": outbound_edges,
            "inboundEdges": inbound_edges,
        }
