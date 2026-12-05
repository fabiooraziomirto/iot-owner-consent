# -*- coding: utf-8 -*-
"""Read-only Horizon façade over the S4T Gateway.

The browser has only the normal Keystone/Horizon session.  The optional gateway basic credential
is consumed server-side by the dashboard container and never returned to JavaScript or templates.
"""
import base64
import json
import os
try:
    from urllib.request import Request, urlopen
    from urllib.error import HTTPError
except ImportError:  # Horizon in the current IoTronic image is Python 2.
    from urllib2 import Request, urlopen
    from urllib2 import HTTPError

from horizon import exceptions
from horizon import messages
from django.views.generic import TemplateView
from django.http import HttpResponseRedirect
from django.utils.translation import ugettext_lazy as _
from openstack_dashboard import api
from openstack_dashboard import policy


class IndexView(TemplateView):
    template_name = 'iot/s4t/index.html'
    page_title = _('S4T Federation')

    def _gateway_request(self, path, authenticated=False, payload=None):
        base = os.environ.get('S4T_GATEWAY_URL', '').rstrip('/')
        if not base:
            raise RuntimeError('S4T_GATEWAY_URL is not configured')
        headers = {'Accept': 'application/json'}
        if authenticated:
            username = os.environ.get('S4T_GATEWAY_USERNAME', '')
            password = os.environ.get('S4T_GATEWAY_PASSWORD', '')
            if not username or not password:
                raise RuntimeError('S4T gateway dashboard credential is not configured')
            token = base64.b64encode(('%s:%s' % (username, password)).encode('utf-8'))
            if not isinstance(token, str):
                token = token.decode('ascii')
            headers['Authorization'] = 'Basic ' + token
        data = None
        if payload is not None:
            data = json.dumps(payload).encode('utf-8')
            headers['Content-Type'] = 'application/json'
        try:
            response = urlopen(Request(base + path, data=data, headers=headers), timeout=8)
            return json.loads(response.read().decode('utf-8'))
        except HTTPError as error:
            # Surface the Gateway's validation detail in Horizon instead of a
            # generic HTTP 400, while keeping registration material server-side.
            detail = error.read().decode('utf-8', 'replace')
            raise RuntimeError(detail or 'Gateway returned HTTP %s' % error.code)

    def _gateway_get(self, path, authenticated=False):
        return self._gateway_request(path, authenticated=authenticated)

    def _can_onboard(self):
        """Only an IoTronic domain administrator can trigger an on-chain request."""
        try:
            return policy.check((("iot", "iot:list_all_boards"),), self.request)
        except Exception:
            return False

    @staticmethod
    def _board_value(board, name, default=None):
        """Read a field from either a novaclient-like resource or its info map."""
        value = getattr(board, name, None)
        if value is not None:
            return value
        info = getattr(board, '_info', {}) or {}
        return info.get(name, default)

    def _iotronic_boards(self):
        """Use the authenticated Horizon request, never a dashboard-side secret.

        The Gateway's discovery route is deliberately administrator-protected.
        Horizon already owns a scoped Keystone session, however, so it can safely
        render the provider's IoTronic inventory without storing or exposing a
        second set of Gateway credentials.
        """
        boards = api.iotronic.board_list(self.request, None, None)
        result = []
        for board in boards:
            result.append({
                'deviceId': self._board_value(board, 'name', self._board_value(board, 'uuid', 'unknown')),
                'uuid': self._board_value(board, 'uuid'),
                'status': self._board_value(board, 'status', 'unknown'),
                'lrVersion': self._board_value(board, 'lr_version', 'unknown'),
                # The S4T-specific state is authoritative only when queried by
                # the Gateway.  Do not call an authenticated Gateway endpoint
                # with a browser credential or infer approval from LR presence.
                'onboardingStatus': 'Not evaluated',
                'readyToConnect': False,
                'alias': None,
                'address': None,
            })
        return result

    def get_context_data(self, **kwargs):
        context = super(IndexView, self).get_context_data(**kwargs)
        context.update({
            'gateway_error': None,
            'boards': [],
            'federation': {},
            'leases': [], 'bootstrap_intents': [],
            'can_onboard': self._can_onboard(),
        })
        try:
            context['boards'] = self._iotronic_boards()
        except Exception:
            # Preserve the S4T status panel if IoTronic inventory is temporarily
            # unavailable; Horizon's normal error handling records the request.
            exceptions.handle(self.request, _('Unable to retrieve IoTronic boards.'))
        try:
            context['federation'] = self._gateway_get('/federation/status')
        except Exception as error:
            context['gateway_error'] = str(error)
            exceptions.handle(self.request, _('Unable to retrieve S4T federation status.'))
            return context
        # Optionally enrich the same local inventory with the authoritative S4T
        # onboarding state.  The credential remains server-side and is never
        # derived from, nor exposed to, the browser session.
        if os.environ.get('S4T_GATEWAY_USERNAME') and os.environ.get('S4T_GATEWAY_PASSWORD'):
            try:
                context['boards'] = self._gateway_get('/boards/discovered', authenticated=True)
                context['bootstrap_intents'] = self._gateway_get('/bootstrap/intents', authenticated=True)
            except Exception as error:
                context['gateway_error'] = str(error)
        return context

    def post(self, request, *args, **kwargs):
        """Request local onboarding for an online provider board.

        This is intentionally a server-side request to the fixed local Gateway
        URL.  A form value can select a board id, but can never select a
        provider, consumer, Lightning-rod endpoint, or arbitrary URL.
        """
        enrollment_id = request.POST.get('enrollment_id', '').strip()
        if enrollment_id:
            try:
                self._gateway_request('/bootstrap/intents/%s/approve' % enrollment_id, authenticated=True,
                                      payload={'alias': request.POST.get('alias', '').strip()})
                messages.success(request, _('Bootstrap approved; waiting for Lightning-rod registration.'))
            except Exception as error:
                messages.error(request, _('Unable to approve bootstrap: %(error)s') % {'error': error})
            return HttpResponseRedirect(request.path)
        device_id = request.POST.get('device_id', '').strip()
        if not self._can_onboard():
            messages.error(request, _('Only an IoTronic domain administrator can request onboarding.'))
            return HttpResponseRedirect(request.path)
        if not device_id:
            messages.error(request, _('A board identifier is required.'))
            return HttpResponseRedirect(request.path)
        try:
            boards = self._gateway_get('/boards/discovered', authenticated=True)
            board = next((item for item in boards if item.get('deviceId') == device_id), None)
            if not board or str(board.get('status', '')).lower() != 'online':
                raise RuntimeError('The selected board is not online in this IoTronic domain.')
            if board.get('onboardingStatus') != 'NotOnboarded':
                raise RuntimeError('The selected board is already being processed or approved.')
            result = self._gateway_request(
                '/boards/%s/onboard' % device_id,
                authenticated=True,
                payload={},
            )
            messages.success(
                request,
                _('Local onboarding requested for %(device)s (transaction %(transaction)s).') % {
                    'device': device_id,
                    'transaction': result.get('tx_hash', 'submitted'),
                },
            )
        except Exception as error:
            messages.error(request, _('Unable to request local onboarding: %(error)s') % {'error': error})
        return HttpResponseRedirect(request.path)


class GraphView(IndexView):
    """Per-domain federation graph: this domain, the external domains it has a live relation
    with, and only the boards that have an *active* cross-domain consent -- a board with no
    FederationConsent activity never appears, regardless of its local onboarding state (see
    docs/s4t-federation-panel-spiegazione.md for the full privacy/direction rationale).

    Deliberately scoped to this one domain's own chain (no aggregation across domains): an
    "inbound" edge (remote board -> this domain) is a confirmed match, verifiable in full here;
    an "outbound" edge (this domain's own board -> an external domain) is only this domain's own
    half of the picture and is always labeled "declared", never "matched".
    """
    template_name = 'iot/s4t/graph.html'
    page_title = _('S4T Federation Graph')

    _MY_X = 220
    _DOMAIN_X_START = 650
    _ROOT_Y = 70
    _LEAF_Y = 480
    _LEAF_SPACING = 70
    _DOMAIN_SPACING = 280

    def get_context_data(self, **kwargs):
        # Skip IndexView's own get_context_data (bootstrap_intents/federation.status are not
        # needed here) and build the graph-specific context directly.
        context = super(IndexView, self).get_context_data(**kwargs)
        context.update({'gateway_error': None, 'svg': None})
        try:
            graph = self._gateway_get('/federation/graph')
            online_boards = [b for b in self._iotronic_boards() if str(b.get('status', '')).lower() == 'online']
            device_bindings = {}
            for board in online_boards:
                device_id = board['deviceId']
                try:
                    identity = self._gateway_get('/federation/device-identity/%s' % device_id)
                    device_bindings[device_id] = identity.get('board')
                except Exception:
                    # A device this domain can't resolve a binding for is not a federation
                    # error -- most local boards simply never called declareDeviceIdentity.
                    device_bindings[device_id] = None
            context['svg'] = self._layout(graph, online_boards, device_bindings)
            context['has_data'] = bool(online_boards) or bool(graph['externalDomains'])
        except Exception as error:
            context['gateway_error'] = str(error)
            exceptions.handle(self.request, _('Unable to retrieve the S4T federation graph.'))
        return context

    @classmethod
    def _short(cls, address):
        return (address[:6] + '...' + address[-4:]) if address and len(address) > 12 else (address or '?')

    @staticmethod
    def _n(value):
        # Django's template engine localizes numeric values (e.g. "520.0" -> "520,0" under a
        # comma-decimal locale) when USE_L10N is on. A comma is not a valid character inside an
        # SVG coordinate attribute, so the browser silently drops the whole value to 0 -- every
        # node collapses onto the origin. Pre-formatting as a plain str here bypasses Django's
        # per-type number formatting entirely, since only int/float/Decimal values get localized.
        return "%.1f" % value

    @classmethod
    def _spread(cls, center, index, count, spacing):
        return center + (index - (count - 1) / 2.0) * spacing

    @classmethod
    def _layout(cls, graph, local_boards, device_bindings):
        """Two-comb tree layout (root north, leaves south), deliberately not a generic force
        graph: it mirrors what the protocol can actually prove from this one domain's own chain
        (see docs/s4t-federation-panel-spiegazione.md). Consent is always board<->domain, never
        board<->board, so a leaf only ever connects to the *root* of the other tree:
          - my board (leaf, left column) -> external domain (root, its own column): outbound,
            "declared" only -- this domain's own half, the remote domain's own acceptance can't
            be confirmed here.
          - their board (leaf, known only because it was mirrored to me) -> this domain (root,
            left column): inbound, "matched" -- the only direction fully verifiable locally.
        The root<->leaf lines within each tree are purely structural grouping (this board
        belongs to this domain's known inventory), not a consent fact, so they're always neutral
        gray, never colored by match status.

        The left tree shows every online IoTronic board (`local_boards`), federated or not --
        this is this domain's own inventory, so there's no privacy reason to hide any of it from
        its own admin. Only a board with BOTH a declareDeviceIdentity binding (device_bindings)
        AND an active declareBoardConsent gets a colored data line to an external domain; the
        rest are still drawn as plain leaves, just unconnected.
        """
        my_root = (cls._MY_X, cls._ROOT_Y)

        my_boards = {}  # board address -> list of outbound edges
        for edge in graph['outboundEdges']:
            my_boards.setdefault(edge['board'], []).append(edge)

        domains = graph['externalDomains']
        domain_leaves = {}  # externalDomainId -> {board -> [inbound edges]}
        for edge in graph['inboundEdges']:
            domain_leaves.setdefault(edge['externalDomainId'], {}).setdefault(edge['board'], []).append(edge)

        leaf_entries = []
        bound_addresses = set()
        for board in local_boards:
            device_id = board['deviceId']
            address = device_bindings.get(device_id)
            edges = my_boards.get(address, []) if address else []
            if address:
                bound_addresses.add(address)
                tooltip = device_id + ' (' + address + ')'
            else:
                tooltip = device_id + ' (no FederationConsent identity declared)'
            leaf_entries.append({'key': device_id, 'label': device_id, 'full': tooltip, 'edges': edges})

        # A board that declared consent but was never bound to a known local deviceId is still
        # real on-chain state -- shown by address rather than silently dropped.
        for address, edges in my_boards.items():
            if address not in bound_addresses:
                leaf_entries.append({'key': address, 'label': cls._short(address), 'full': address, 'edges': edges})

        my_leaves = []
        my_leaf_pos = {}
        for i, entry in enumerate(leaf_entries):
            x = cls._spread(cls._MY_X, i, len(leaf_entries), cls._LEAF_SPACING)
            my_leaf_pos[entry['key']] = (x, cls._LEAF_Y)
            my_leaves.append({
                'x': cls._n(x), 'y': cls._n(cls._LEAF_Y),
                'label': entry['label'], 'full': entry['full'],
                'federated': bool(entry['edges']),
            })

        structural_lines = []
        for x, y in my_leaf_pos.values():
            structural_lines.append({
                'x1': cls._n(my_root[0]), 'y1': cls._n(my_root[1]), 'x2': cls._n(x), 'y2': cls._n(y),
            })

        domain_trees = []
        root_lines = []
        data_lines = []
        for d, domain in enumerate(domains):
            dx = cls._DOMAIN_X_START + d * cls._DOMAIN_SPACING
            droot = (dx, cls._ROOT_Y)

            leaves_for_domain = domain_leaves.get(domain, {})
            leaf_list = sorted(leaves_for_domain.keys())
            leaves = []
            leaf_pos = {}
            for i, board in enumerate(leaf_list):
                lx = cls._spread(dx, i, len(leaf_list), cls._LEAF_SPACING)
                leaf_pos[board] = (lx, cls._LEAF_Y)
                leaves.append({'x': cls._n(lx), 'y': cls._n(cls._LEAF_Y), 'label': cls._short(board), 'full': board})
                for edge in leaves_for_domain[board]:
                    data_lines.append({
                        'x1': cls._n(lx), 'y1': cls._n(cls._LEAF_Y),
                        'x2': cls._n(my_root[0]), 'y2': cls._n(my_root[1]),
                        'matched': True, 'stack': edge['stackId'],
                    })
                structural_lines.append({
                    'x1': cls._n(dx), 'y1': cls._n(cls._ROOT_Y), 'x2': cls._n(lx), 'y2': cls._n(cls._LEAF_Y),
                })

            any_matched_here = bool(leaf_list)
            root_lines.append({
                'x1': cls._n(my_root[0]), 'y1': cls._n(my_root[1]), 'x2': cls._n(dx), 'y2': cls._n(cls._ROOT_Y),
                'matched': any_matched_here,
            })
            domain_trees.append({
                'root': {'x': cls._n(dx), 'y': cls._n(cls._ROOT_Y), 'label': cls._short(domain), 'full': domain},
                'leaves': leaves,
            })

        for entry in leaf_entries:
            if not entry['edges']:
                continue
            bx, by = my_leaf_pos[entry['key']]
            for edge in entry['edges']:
                dx_target = None
                for d, domain in enumerate(domains):
                    if domain == edge['externalDomainId']:
                        dx_target = cls._DOMAIN_X_START + d * cls._DOMAIN_SPACING
                        break
                if dx_target is None:
                    continue
                data_lines.append({
                    'x1': cls._n(bx), 'y1': cls._n(by),
                    'x2': cls._n(dx_target), 'y2': cls._n(cls._ROOT_Y),
                    'matched': False, 'stack': edge['stackId'],
                })

        return {
            'myRoot': {'x': cls._n(my_root[0]), 'y': cls._n(my_root[1])},
            'myLeaves': my_leaves,
            'domains': domain_trees,
            'structuralLines': structural_lines,
            'rootLines': root_lines,
            'dataLines': data_lines,
        }
