(() => {
  const els = {
    subtitle: document.getElementById("subtitle"),
    locText: document.getElementById("loc-text"),
    main: document.getElementById("main-content"),
    footer: document.getElementById("app-footer"),
    sourceMeta: document.getElementById("source-meta"),
    btnGps: document.getElementById("btn-gps"),
    btnChangeLoc: document.getElementById("btn-change-loc"),
    modal: document.getElementById("loc-modal"),
    btnCloseModal: document.getElementById("btn-close-modal"),
    btnModalGps: document.getElementById("btn-modal-gps"),
    searchForm: document.getElementById("search-form"),
    geoInput: document.getElementById("geo-input"),
    geoResults: document.getElementById("geo-results"),
    provinceFilter: document.getElementById("province-filter"),
    provinceList: document.getElementById("province-list"),
    installHint: document.getElementById("ios-install-hint"),
    btnCloseHint: document.getElementById("btn-close-hint"),
  };

  let allProvinces = [];
  let lastPayload = null;
  let filterQuery = "";

  const isIOS = /iP(hone|ad|od)/i.test(navigator.userAgent);
  const isStandalone = window.matchMedia("(display-mode: standalone)").matches || window.navigator.standalone === true;

  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }

  if (isIOS && !isStandalone && !localStorage.getItem("hide_install_hint")) {
    els.installHint.classList.remove("hidden");
  }

  els.btnCloseHint?.addEventListener("click", () => {
    els.installHint.classList.add("hidden");
    localStorage.setItem("hide_install_hint", "1");
  });

  function esc(str) {
    return String(str || "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;");
  }

  function normalizeTr(str) {
    return String(str || "")
      .replaceAll("İ", "i")
      .replaceAll("I", "i")
      .replaceAll("ı", "i")
      .replaceAll("Ş", "s")
      .replaceAll("ş", "s")
      .replaceAll("Ğ", "g")
      .replaceAll("ğ", "g")
      .replaceAll("Ü", "u")
      .replaceAll("ü", "u")
      .replaceAll("Ö", "o")
      .replaceAll("ö", "o")
      .replaceAll("Ç", "c")
      .replaceAll("ç", "c")
      .toLowerCase()
      .trim();
  }

  function mapUrlFor(pharmacy) {
    if (pharmacy.lat != null && pharmacy.lng != null) {
      const q = `${pharmacy.lat},${pharmacy.lng}`;
      return isIOS
        ? `https://maps.apple.com/?daddr=${q}&dirflg=d`
        : `https://www.google.com/maps/dir/?api=1&destination=${q}`;
    }
    const addr = encodeURIComponent(`${pharmacy.name} ${pharmacy.address || ""} ${lastPayload?.province || ""}`);
    return isIOS
      ? `https://maps.apple.com/?q=${addr}`
      : `https://www.google.com/maps/search/?api=1&query=${addr}`;
  }

  function googleMapUrlFor(pharmacy) {
    if (pharmacy.lat != null && pharmacy.lng != null) {
      return `https://www.google.com/maps/dir/?api=1&destination=${pharmacy.lat},${pharmacy.lng}`;
    }
    const addr = encodeURIComponent(`${pharmacy.name} ${pharmacy.address || ""} ${lastPayload?.province || ""}`);
    return `https://www.google.com/maps/search/?api=1&query=${addr}`;
  }

  function showLoading(title, desc) {
    els.footer.classList.add("hidden");
    els.main.innerHTML = `
      <div class="state-card">
        <div class="spinner" aria-hidden="true"></div>
        <h2>${esc(title)}</h2>
        <p>${esc(desc)}</p>
      </div>
    `;
  }

  function showError(title, desc) {
    els.main.innerHTML = `
      <div class="state-card">
        <h2>${esc(title)}</h2>
        <p>${esc(desc)}</p>
        <button id="btn-err-manual" class="primary-btn full-width" type="button">İl veya Adres Seç</button>
      </div>
    `;
    document.getElementById("btn-err-manual")?.addEventListener("click", openModal);
  }

  function renderResults(data) {
    lastPayload = data;
    els.subtitle.textContent = data.chamber_name;
    els.locText.textContent = data.location_label || data.province;

    els.sourceMeta.innerHTML = `
      Veri kaynağı: <a href="${esc(data.chamber_url)}" target="_blank" rel="noopener">${esc(data.chamber_name)}</a>
      · Güncelleme: ${esc(data.updated_at)}
    `;
    els.footer.classList.remove("hidden");

    const allList = data.pharmacies || [];
    if (data.mode === "official_link" || allList.length === 0) {
      const districtChips = (data.districts || [])
        .slice(0, 24)
        .map((d) => `<button class="chip" type="button" data-dist="${esc(d)}">${esc(d)}</button>`)
        .join("");

      els.main.innerHTML = `
        <div class="official-card">
          <h2>${esc(data.province)} Nöbetçi Eczaneler</h2>
          <p>${esc(data.source_note || "Bu ilin güncel listesini doğrudan resmi Eczacı Odası sayfasından açabilirsiniz.")}</p>
          <a class="btn btn-map" href="${esc(data.chamber_url)}" target="_blank" rel="noopener">
            🏥 ${esc(data.chamber_name)} Sayfasını Aç
          </a>
          <a class="btn btn-outline" href="${esc(data.edevlet_url)}" target="_blank" rel="noopener">
            🇹🇷 e-Devlet TİTCK Nöbetçi Eczane
          </a>
          ${districtChips ? `<div><p style="margin-bottom:8px;font-size:12.5px;">İlçe seçip tekrar deneyebilirsiniz:</p><div class="district-chips">${districtChips}</div></div>` : ""}
        </div>
      `;
      els.main.querySelectorAll(".chip").forEach((chip) => {
        chip.addEventListener("click", () => {
          loadByParams({ province: data.province, district: chip.dataset.dist });
        });
      });
      return;
    }

    const qNorm = normalizeTr(filterQuery);
    const filtered = qNorm
      ? allList.filter((p) =>
          normalizeTr(`${p.name} ${p.district} ${p.address}`).includes(qNorm)
        )
      : allList;

    const nearest = filtered[0];
    const others = filtered.slice(1);

    const heroHtml = nearest
      ? `
        <article class="hero-card">
          <div class="card-badges">
            <span class="badge-nearest">${data.using_gps ? "★ Size En Yakın" : "★ Önerilen Eczane"}</span>
            ${nearest.distance_label ? `<span class="badge-distance">${esc(nearest.distance_label)}</span>` : ""}
          </div>
          <h2 class="pharmacy-title">${esc(nearest.name)}</h2>
          ${nearest.district ? `<p class="pharmacy-district">${esc(nearest.district)}</p>` : ""}
          ${nearest.address ? `<p class="pharmacy-address">📍 ${esc(nearest.address)}</p>` : ""}
          ${nearest.hours ? `<p class="pharmacy-hours">🕒 ${esc(nearest.hours)}</p>` : ""}
          <div class="action-grid">
            ${
              nearest.tel
                ? `<a class="btn btn-call" href="tel:${esc(nearest.tel)}">📞 Ara</a>`
                : `<span class="btn btn-outline" style="opacity:.6">Telefon Yok</span>`
            }
            <a class="btn btn-map" href="${esc(mapUrlFor(nearest))}" target="_blank" rel="noopener">🧭 Yol Tarifi</a>
            ${
              isIOS
                ? `<a class="btn btn-outline btn-full" href="${esc(googleMapUrlFor(nearest))}" target="_blank" rel="noopener">Google Haritalar'da Aç</a>`
                : ""
            }
          </div>
        </article>
      `
      : `<div class="state-card"><p>Aramanızla eşleşen nöbetçi eczane bulunamadı.</p></div>`;

    const othersHtml = others
      .map(
        (p) => `
          <article class="pharmacy-card">
            <div class="card-badges">
              <span class="pharmacy-district" style="margin:0">${esc(p.district || data.province)}</span>
              ${p.distance_label ? `<span class="badge-distance">${esc(p.distance_label)}</span>` : ""}
            </div>
            <h4 class="pharmacy-title">${esc(p.name)}</h4>
            ${p.address ? `<p class="pharmacy-address">${esc(p.address)}</p>` : ""}
            ${p.hours ? `<p class="pharmacy-hours">🕒 ${esc(p.hours)}</p>` : ""}
            <div class="card-actions-compact">
              ${
                p.tel
                  ? `<a class="btn btn-call" href="tel:${esc(p.tel)}">📞 ${esc(p.phone || "Ara")}</a>`
                  : ""
              }
              <a class="btn btn-map" href="${esc(mapUrlFor(p))}" target="_blank" rel="noopener">🧭 Yol Tarifi</a>
            </div>
          </article>
        `
      )
      .join("");

    els.main.innerHTML = `
      ${data.mode === "partial" ? `<div class="install-hint"><div class="install-hint-body">${esc(data.source_note)} <a href="${esc(data.chamber_url)}" target="_blank" rel="noopener" style="color:var(--red);font-weight:700">Resmi Sayfayı Aç</a></div></div>` : ""}
      ${heroHtml}
      <div class="list-header">
        <h3>${others.length ? "Diğer Nöbetçi Eczaneler" : "Liste"}</h3>
        <span class="count-pill">${filtered.length} eczane</span>
      </div>
      <input id="pharmacy-filter" class="filter-input" type="search" placeholder="Eczane adı veya ilçe ara..." value="${esc(filterQuery)}" />
      <div class="pharmacy-list">${othersHtml}</div>
    `;

    const filterInput = document.getElementById("pharmacy-filter");
    filterInput?.addEventListener("input", (e) => {
      filterQuery = e.target.value;
      const pos = filterInput.selectionStart;
      renderResults(lastPayload);
      const nextInput = document.getElementById("pharmacy-filter");
      if (nextInput) {
        nextInput.focus();
        nextInput.setSelectionRange(pos, pos);
      }
    });
  }

  async function loadByParams(params, saveChoice = true) {
    filterQuery = "";
    showLoading("Nöbetçi eczaneler getiriliyor", "İlinizin Eczacı Odası sayfasından güncel veriler alınıyor...");
    const slowTimer = setTimeout(() => {
      const desc = els.main.querySelector(".state-card p");
      if (desc) {
        desc.textContent = "Sunucu uyanıyor veya Eczacı Odası sayfasından yanıt bekleniyor, lütfen birkaç saniye bekleyin...";
      }
    }, 3500);
    const qs = new URLSearchParams(params);
    try {
      const resp = await fetch(`/api/nearby?${qs.toString()}`);
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      if (saveChoice) {
        localStorage.setItem("last_location_params", JSON.stringify(params));
      }
      renderResults(data);
    } catch (err) {
      const host = window.location.hostname || "";
      const isLocalMacHost =
        host === "localhost" ||
        host === "127.0.0.1" ||
        host.startsWith("192.168.") ||
        host.startsWith("10.") ||
        /^172\.(1[6-9]|2\d|3[0-1])\./.test(host);

      if (isLocalMacHost) {
        showError(
          "Mac / Ev Wi-Fi Bağlantısı Yok",
          `Bu uygulama şu an evdeki Mac'inizin yerel adresine (${host}) bağlı. Dışarıda LTE/4G/5G ile çalışması için bulut (Vercel/Render) adresinden açıp Ana Ekrana Eklemeniz gerekir.`
        );
      } else {
        showError(
          "Bağlantı Hatası",
          `Sunucuya veya eczacı odası sayfasına şu an ulaşılamadı (${err?.message || "Ağ hatası"}). İnternet bağlantınızı kontrol edip tekrar deneyin.`
        );
      }
    } finally {
      clearTimeout(slowTimer);
    }
  }

  function requestGPS() {
    if (!navigator.geolocation) {
      els.locText.textContent = "GPS desteklenmiyor";
      openModal();
      return;
    }
    showLoading("Konumunuz alınıyor", "iPhone konum izni sorulursa lütfen 'İzin Ver'e dokunun.");
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        loadByParams({
          lat: pos.coords.latitude.toFixed(6),
          lng: pos.coords.longitude.toFixed(6),
        });
      },
      (err) => {
        const saved = localStorage.getItem("last_location_params");
        if (saved) {
          try {
            loadByParams(JSON.parse(saved), false);
            return;
          } catch {}
        }
        const reason =
          window.isSecureContext === false
            ? "iPhone Safari, güvenli (HTTPS) olmayan yerel bağlantıda GPS izni vermiyor. Aşağıdan ilinizi veya semtinizi seçerek hemen kullanabilirsiniz."
            : "Konum izni alınamadı. Aşağıdan bulunduğunuz ili veya semti seçebilirsiniz.";
        els.locText.textContent = "İl / Adres Seçin";
        showError("Konum Alınamadı", reason);
      },
      { enableHighAccuracy: true, timeout: 9000, maximumAge: 120000 }
    );
  }

  async function loadProvinces() {
    try {
      const resp = await fetch("/api/provinces");
      const data = await resp.json();
      allProvinces = data.provinces || [];
      renderProvinceList("");
    } catch {}
  }

  function renderProvinceList(query) {
    const q = normalizeTr(query);
    const items = q
      ? allProvinces.filter((p) => normalizeTr(p.province).includes(q) || p.plate.includes(q))
      : allProvinces;
    els.provinceList.innerHTML = items
      .map(
        (p) => `
          <button class="province-item" type="button" data-province="${esc(p.province)}">
            <span>${esc(p.province)}</span>
            <span class="province-plate">${esc(p.plate)}</span>
          </button>
        `
      )
      .join("");
    els.provinceList.querySelectorAll(".province-item").forEach((btn) => {
      btn.addEventListener("click", () => {
        closeModal();
        loadByParams({ province: btn.dataset.province });
      });
    });
  }

  function openModal() {
    if (!allProvinces.length) {
      loadProvinces();
    }
    els.modal.classList.remove("hidden");
  }

  function closeModal() {
    els.modal.classList.add("hidden");
  }

  els.btnGps.addEventListener("click", requestGPS);
  els.btnChangeLoc.addEventListener("click", openModal);
  els.btnCloseModal.addEventListener("click", closeModal);
  els.modal.addEventListener("click", (e) => {
    if (e.target === els.modal) closeModal();
  });

  els.btnModalGps.addEventListener("click", () => {
    closeModal();
    requestGPS();
  });

  els.provinceFilter.addEventListener("input", (e) => {
    renderProvinceList(e.target.value);
  });

  els.searchForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const q = els.geoInput.value.trim();
    if (!q) return;
    els.geoResults.innerHTML = `<div style="font-size:13px;color:var(--muted)">Aranıyor...</div>`;
    try {
      const resp = await fetch(`/api/geocode?q=${encodeURIComponent(q)}`);
      const data = await resp.json();
      const rows = data.results || [];
      if (!rows.length) {
        els.geoResults.innerHTML = `<div style="font-size:13px;color:var(--muted)">Sonuç bulunamadı, aşağıdan il seçebilirsiniz.</div>`;
        return;
      }
      els.geoResults.innerHTML = rows
        .map(
          (r, idx) => `
            <button class="geo-item" type="button" data-idx="${idx}">
              📍 ${esc(r.label)}
            </button>
          `
        )
        .join("");
      els.geoResults.querySelectorAll(".geo-item").forEach((btn) => {
        btn.addEventListener("click", () => {
          const item = rows[Number(btn.dataset.idx)];
          closeModal();
          loadByParams({
            lat: item.lat.toFixed(6),
            lng: item.lng.toFixed(6),
            province: item.province || "",
            district: item.district || "",
          });
        });
      });
    } catch {
      els.geoResults.innerHTML = `<div style="font-size:13px;color:var(--muted)">Adres araması şu an yanıt vermedi.</div>`;
    }
  });

  loadProvinces();
  requestGPS();
})();
