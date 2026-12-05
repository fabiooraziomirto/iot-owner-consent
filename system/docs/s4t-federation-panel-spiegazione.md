# "S4T Federation" panel (Horizon) — explanation

File: `iotronic-s4t-ui/s4t_horizon/templates/iot/s4t/index.html` + `views.py`
(package committed on branch `feature/s4t-bootstrap`, commit `c1029b1`, not yet tested in a browser)

## 1. Introductory sentence

> "Lightning-rod remains registered with this IoTronic domain. Federation and leases authorize
> cloud use; they never create a second Lightning-rod connection."

Reminder of the architectural constraint: a board has **always and only one** WAMP/LR
connection to its own domain. Federation, leases and S4T bootstrap are all on-chain
authorization metadata — never a second remote control channel.

## 2. "IoTronic boards on this provider" table

- Populated by `IndexView._iotronic_boards()` (Horizon's native IoTronic API), then enriched
  from `/boards/discovered` on the Gateway if server-side credentials are configured.
- `Local onboarding` column = on-chain state (`NotOnboarded` / `Pending` / `Approved`),
  independent of the LR state (`online`/`offline`).
- **"Pair with S4T"** button visible only if: the user is a domain admin (`can_onboard`), the board is
  online, `Local onboarding == NotOnboarded`.

## 3. "Pre-LR bootstrap intents" table

- From `/bootstrap/intents` (Gateway) → `BootstrapIntentDeclared` events on
  `S4TBootstrapRegistry.sol` that are still active and not approved.
- The approval form asks only for a textual `alias`, POST to
  `/bootstrap/intents/<id>/approve` — never an LR endpoint or a credential.

## 4. "Federation policy and consent"

- From `/federation/status` (Gateway) → mirrored `FederationConsent.matchCrossDomainConsent`.
- Empty if no board yet has an active cross-domain consent with another domain.

## 5. Full flow of the "Pair with S4T" button

1. **Browser**: classic HTML POST (no JS) with hidden `device_id`, CSRF token.
2. **Horizon (`IndexView.post`)**: re-checks `can_onboard()`, then re-checks via the Gateway
   (`/boards/discovered`) that the board is still online and `NotOnboarded` — it does not trust the
   state shown a moment earlier on the page.
3. **Gateway (`onboard_discovered_board`)**: requires `ONBOARDING_OWNER_ADDRESS` to be configured,
   re-verifies the IoTronic state and the on-chain state (409 if already Pending/Approved), then calls
   `chain_client.request_onboarding(device_id, owner_address)`.
4. **On-chain**: `OnboardingTrust.requestOnboarding(deviceId, owner)`, signed with the domain's
   administrative key (not the board's) → creates a `Request` in state
   **`Pending`**. This is only the creation of the request, not yet approval.
5. **Subsequent approval** (asynchronous, not part of the click):
   - **Local allowlist**: `owner-auto-approver` compares the `deviceId` prefix with
     `trusted-devices.json` and calls `approve()` if it matches (default-deny otherwise).
   - **Federation** (`approveViaFederation`, permissionless): it is triggered only if there is a
     `FederationConsent.matchCrossDomainConsent` match for that board — not applicable to
     a purely local board.
6. **UI**: success message with `tx_hash`, redirect to the same page; the state goes to
   `Pending` then (when the auto-approver runs) to `Approved`/"Paired".

No step of this flow touches Lightning-rod or opens a WAMP session.

## 6. Real use case

Administrator of Domain A, new physical board connected: LR connects to IoTronic
normally (no S4T intervention needed), but at the `OnboardingTrust` level the board does not
exist yet — it cannot be leased nor build up a cross-domain federation consent,
because both require upstream that it be already "eligible" locally.

"Pair with S4T" is this first step: it authorizes the board at the on-chain trust level in its
own domain. If its `deviceId` falls within a trusted stack, approval is automatic
(designed for a growing device fleet, not for manual one-by-one approvals). Only after
being `Approved` locally does the board become a valid candidate for local leasing or, in
the future, federation towards a partner domain — the sharp separation between "this board is mine and
I recognize it" and "this board can be used by an external domain" is the core of the
paper's proposal (dual-consent federation, not unilateral trust).

The two `bootstrap-a-*` boards seen in the local instance are test data from a
previous session, not a real production case.
