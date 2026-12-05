document.addEventListener("DOMContentLoaded", () => {
    const sections = {
        domainA: document.querySelector('.federation-domain[data-domain="domainA"]'),
        domainB: document.querySelector('.federation-domain[data-domain="domainB"]'),
    };

    const fetchFederationState = async () => {
        try {
            const response = await fetch("/api/federation");
            if (!response.ok) {
                return;
            }
            const data = await response.json();
            renderDomain(sections.domainA, data.domainA);
            renderDomain(sections.domainB, data.domainB);
        } catch (error) {
            console.error("Fetch error:", error);
        }
    };

    const renderDomain = (section, domain) => {
        if (!section || !domain) return;
        renderRelayerStatus(section.querySelector(".relayer-status"), domain);
        renderMatches(section.querySelector(".match-table tbody"), domain);
        renderEvents(section.querySelector(".events-table tbody"), domain);
    };

    const renderRelayerStatus = (container, domain) => {
        if (domain.error) {
            container.innerHTML = `<div class="error">${domain.error}</div>`;
            return;
        }
        if (domain.relayer) {
            const r = domain.relayer;
            const badge = r.relayer_running ? "attivo" : "fermo";
            container.innerHTML = `
                <p><strong>Relayer:</strong> ${badge}
                (${r.source_domain} &rarr; ${r.destination_domain}),
                ultimo blocco processato: ${r.last_processed_block}</p>`;
        } else if (domain.relayerError) {
            container.innerHTML = `<p class="error">${domain.relayerError}</p>`;
        }
    };

    const renderMatches = (tbody, domain) => {
        const matches = domain.federation && domain.federation.matches;
        if (!matches || matches.length === 0) {
            tbody.innerHTML = '<tr><td colspan="4">Nessun match noto</td></tr>';
            return;
        }
        tbody.innerHTML = "";
        matches.forEach((m) => {
            const tr = document.createElement("tr");
            const esito = m.matched ? "federazione attiva" : "non attiva";
            tr.innerHTML = `
                <td>${m.board}</td>
                <td>${m.stackId}</td>
                <td>${m.remoteDomainId}</td>
                <td>${esito} (dominio: ${m.domainLevelOk ? "ok" : "no"}, board: ${m.boardLevelOk ? "ok" : "no"})</td>`;
            tbody.appendChild(tr);
        });
    };

    const renderEvents = (tbody, domain) => {
        const events = domain.federation && domain.federation.events;
        if (!events || events.length === 0) {
            tbody.innerHTML = '<tr><td colspan="3">Nessun evento</td></tr>';
            return;
        }
        tbody.innerHTML = "";
        events.slice().reverse().forEach((e) => {
            const tr = document.createElement("tr");
            const detail = Object.entries(e.args || {})
                .map(([k, v]) => `${k}=${v}`)
                .join(", ");
            tr.innerHTML = `<td>${e.blockNumber}</td><td>${e.event}</td><td>${detail}</td>`;
            tbody.appendChild(tr);
        });
    };

    fetchFederationState();
    setInterval(fetchFederationState, 5000);
});
