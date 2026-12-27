/* ============================================================
   이동평균선 카드 (index.html 안에 붙는 인라인 위젯)
   - ma.json : 워크플로가 매일 갱신하는 확정 봉 종가 합(prevSum) + 확정 SMA
   - 현재가   : BTC는 브라우저에서 5초마다 직접 조회(Coinbase → Binance → CoinGecko
                → live.json → ma.json 마지막 종가) 순서로 사용
   - 이평선은 BTC 주봉만 표시한다 (BTC 일봉선·MSTR 이평선은 2026-12-07 사용자 요청으로 제거)
   - script.js 는 건드리지 않는다. 전역 이름이 겹치지 않도록 IIFE 안에서만 동작하고,
     DOM id/class 는 ma- 접두사만 쓴다.
   ============================================================ */
(function () {
    "use strict";

    var card = document.getElementById("maCard");
    if (!card) return;

    // BTC 주봉선만 표시한다 (BTC 일봉선·MSTR 이평선은 2026-12-07 사용자 요청으로 제거).
    var WEEKLY_PERIODS = [50, 100, 120, 150, 200, 300, 333, 350, 365, 380, 400, 425, 433, 450, 463, 480, 500, 524];
    // 580·600주선은 BTC-USD 에만 표시한다 (ma.json 의 weeklyExtra). 607·618주선도 함께.
    var BTC_WEEKLY_PERIODS = WEEKLY_PERIODS.concat([580, 600, 607, 618]);
    // 🚦 480·500·524주선만 신호등 색상(초록·노랑·빨강)으로 구분한다. 다른 주봉선은 그대로.
    var TRAFFIC_CLASS = { 480: "ma-tl-g", 500: "ma-tl-y", 524: "ma-tl-r" };
    var BTC_POLL_MS = 5000;        // BTC 실시간 시세 주기
    var LIVE_POLL_MS = 60000;      // live.json(BTC 폴백) 확인 주기
    var MA_RELOAD_MS = 600000;     // ma.json 다시 읽는 주기 (10분)
    var STALE_HOURS = 48;

    var state = {
        ma: null,
        maError: null,
        btcPrice: null,
        btcSource: null,
        btcAt: null,
        btcFailures: 0,
        btcBusy: false,
        live: null,
        liveError: null,
        mvrvRange: 30,
        mvrvSelKey: null,
        mvrvChartArgs: null,
        mvrvChartSig: "",
        mvrvChartGeom: null,
        mvrvPinned: false
    };

    function el(id) {
        return document.getElementById(id);
    }

    function fetchTimeout(url, ms) {
        var controller = new AbortController();
        var timer = setTimeout(function () { controller.abort(); }, ms);
        return fetch(url, { signal: controller.signal, cache: "no-store" })
            .finally(function () { clearTimeout(timer); });
    }

    // ── 표시 형식 ────────────────────────────────────────────
    function fmtPrice(value) {
        if (!Number.isFinite(value)) return "—";
        var digits = Math.abs(value) >= 1000 ? 0 : 2;
        return "$" + value.toLocaleString("en-US", {
            minimumFractionDigits: digits,
            maximumFractionDigits: digits
        });
    }

    function fmtGap(value) {
        if (!Number.isFinite(value)) return "—";
        return (value > 0 ? "+" : "") + value.toFixed(2) + "%";
    }

    function gapClass(value) {
        if (!Number.isFinite(value)) return "ma-flat";
        if (value > 0.0001) return "ma-up";
        if (value < -0.0001) return "ma-down";
        return "ma-flat";
    }

    function fmtKst(isoString, withDate) {
        if (!isoString) return "—";
        var date = new Date(isoString);
        if (isNaN(date.getTime())) return "—";
        var parts = new Intl.DateTimeFormat("ko-KR", {
            timeZone: "Asia/Seoul",
            year: "numeric",
            month: "2-digit",
            day: "2-digit",
            hour: "2-digit",
            minute: "2-digit",
            second: "2-digit",
            hourCycle: "h23"
        }).formatToParts(date).reduce(function (acc, part) {
            acc[part.type] = part.value;
            return acc;
        }, {});
        var clock = parts.hour + ":" + parts.minute + (withDate ? "" : ":" + parts.second);
        return withDate ? parts.month + "-" + parts.day + " " + clock : clock;
    }

    function hoursSince(isoString) {
        if (!isoString) return null;
        var time = new Date(isoString).getTime();
        if (!Number.isFinite(time)) return null;
        return (Date.now() - time) / 3600000;
    }

    function fmtAge(hours) {
        if (hours === null) return "";
        if (hours < 1) return "방금 전";
        if (hours < 48) return Math.round(hours) + "시간 전";
        return Math.round(hours / 24) + "일 전";
    }

    // 입력칸에 들어 있는 숫자만 읽는다 ("—" · "불러오는 중" 같은 표시는 null).
    function inputNumber(id) {
        var node = el(id);
        if (!node) return null;
        var value = parseFloat(String(node.value).replace(/[^0-9.\-]/g, ""));
        return Number.isFinite(value) && value > 0 ? value : null;
    }

    function autoSyncOn() {
        var toggle = el("autoSyncToggle");
        return !toggle || toggle.checked;
    }

    // ── ma.json ────────────────────────────────────────────
    async function loadMa() {
        try {
            var res = await fetchTimeout("ma.json?_=" + Date.now(), 12000);
            if (!res.ok) throw new Error("HTTP " + res.status);
            var data = await res.json();
            if (!data || !data.symbols) throw new Error("형식 오류");
            state.ma = data;
            state.maError = null;
        } catch (error) {
            state.maError = error;
        }
        render();
    }

    // ── live.json (BTC 폴백) ────────────────────────────────
    async function loadLive() {
        try {
            var res = await fetchTimeout("live.json?_=" + Date.now(), 6000);
            if (!res.ok) throw new Error("HTTP " + res.status);
            var data = await res.json();
            state.live = data || null;
            state.liveError = null;
        } catch (error) {
            state.liveError = error;
        }
        render();
    }

    // ── BTC 실시간 시세 ─────────────────────────────────────
    async function fromCoinbase() {
        var res = await fetchTimeout("https://api.coinbase.com/v2/prices/spot?currency=USD", 3500);
        if (!res.ok) throw new Error("coinbase " + res.status);
        var data = await res.json();
        var value = parseFloat(data && data.data && data.data.amount);
        if (!(value > 0)) throw new Error("coinbase 값 없음");
        return { price: value, source: "Coinbase" };
    }

    async function fromBinance() {
        var res = await fetchTimeout("https://api.binance.com/api/v3/ticker/price?symbol=BTCUSDT", 3500);
        if (!res.ok) throw new Error("binance " + res.status);
        var data = await res.json();
        var value = parseFloat(data && data.price);
        if (!(value > 0)) throw new Error("binance 값 없음");
        return { price: value, source: "Binance" };
    }

    async function fromGecko() {
        var res = await fetchTimeout("https://api.coingecko.com/api/v3/simple/price?ids=bitcoin&vs_currencies=usd", 3500);
        if (!res.ok) throw new Error("coingecko " + res.status);
        var data = await res.json();
        var value = parseFloat(data && data.bitcoin && data.bitcoin.usd);
        if (!(value > 0)) throw new Error("coingecko 값 없음");
        return { price: value, source: "CoinGecko" };
    }

    async function pollBtc() {
        // 수동 모드에서는 사용자가 넣은 입력값을 그대로 쓰고 외부 호출은 하지 않는다.
        if (!autoSyncOn()) { render(); return; }
        if (state.btcBusy) return;
        state.btcBusy = true;

        try {
            var sources = [fromCoinbase, fromBinance, fromGecko];
            for (var i = 0; i < sources.length; i++) {
                try {
                    var result = await sources[i]();
                    state.btcPrice = result.price;
                    state.btcSource = result.source;
                    state.btcAt = new Date().toISOString();
                    state.btcFailures = 0;
                    return;
                } catch (error) { /* 다음 소스로 */ }
            }

            state.btcFailures += 1;
            // 3회 연속 실패하면 live.json 값으로 대체한다.
            if (state.btcFailures >= 3 && state.live && Number.isFinite(Number(state.live.btcPrice)) && Number(state.live.btcPrice) > 0) {
                state.btcPrice = Number(state.live.btcPrice);
                state.btcSource = "live.json";
                state.btcAt = state.live.updatedAt || null;
            }
        } finally {
            state.btcBusy = false;
            render();
        }
    }

    // ── 현재가 결정 ────────────────────────────────────────
    function quoteFor(symbolKey, prefix) {
        var data = (state.ma && state.ma.symbols && state.ma.symbols[symbolKey]) || {};
        var auto = autoSyncOn();

        if (!auto) {
            var manual = inputNumber("btcPrice");
            if (manual) return { price: manual, source: "입력", kind: "manual" };
        }
        if (Number.isFinite(state.btcPrice) && state.btcPrice > 0) {
            return {
                price: state.btcPrice,
                source: state.btcSource || "실시간",
                kind: state.btcSource === "live.json" ? "fallback" : "live"
            };
        }
        var fromInput = inputNumber("btcPrice");
        if (fromInput) return { price: fromInput, source: "실시간", kind: "live" };
        if (state.live && Number(state.live.btcPrice) > 0) {
            return { price: Number(state.live.btcPrice), source: "live.json", kind: "fallback" };
        }
        if (Number.isFinite(data.lastPrice)) {
            return { price: data.lastPrice, source: "종가", kind: "closed" };
        }
        return { price: null, source: "—", kind: "none" };
    }

    // ── 렌더링 ─────────────────────────────────────────────
    function rowsHtml(price) {
        var data = state.ma && state.ma.symbols ? state.ma.symbols["BTC-USD"] : null;
        if (!data) return '<tr><td colspan="3" class="ma-loading">ma.json 에 데이터가 없습니다.</td></tr>';

        var block = data.weekly || {};
        var periods = BTC_WEEKLY_PERIODS;
        var unit = "주";

        return periods.map(function (period) {
            var cell = block[String(period)];
            var rowCls = 'ma-row' + (TRAFFIC_CLASS[period] ? ' ' + TRAFFIC_CLASS[period] : '');
            if (!cell || !cell.available) {
                return '<tr class="' + rowCls + '"><td class="ma-l">' + period + unit + '</td>' +
                    '<td class="ma-flat">데이터 부족</td><td class="ma-r ma-flat">—</td></tr>';
            }
            var prevSum = Number(cell.prevSum);
            var closedSma = Number(cell.closedSma);
            var sma = Number.isFinite(price) ? (prevSum + price) / period : closedSma;
            var gap = Number.isFinite(price) && sma > 0 ? ((price - sma) / sma) * 100 : null;
            return '<tr class="' + rowCls + '"><td class="ma-l">' + period + unit + '</td>' +
                '<td class="ma-price">' + fmtPrice(sma) + '</td>' +
                '<td class="ma-r ' + gapClass(gap) + '">' + fmtGap(gap) + '</td></tr>';
        }).join("");
    }

    // BTC 주봉 이평선만 그린다 (BTC 일봉선·MSTR 이평선은 2026-12-07 사용자 요청으로 제거).
    function renderSymbol() {
        var body = el("maBtcBody");
        var priceEl = el("maBtcPrice");
        var tagEl = el("maBtcSource");
        var subEl = el("maBtcSub");

        var data = state.ma && state.ma.symbols ? state.ma.symbols["BTC-USD"] : null;
        if (!data) {
            if (body) body.innerHTML = '<tr><td colspan="3" class="ma-loading">ma.json 을 불러오지 못했습니다.</td></tr>';
            if (priceEl) priceEl.textContent = "—";
            return;
        }

        var quote = quoteFor("BTC-USD");

        if (priceEl) priceEl.textContent = Number.isFinite(quote.price) ? fmtPrice(quote.price) : "—";

        if (tagEl) {
            tagEl.textContent = quote.source;
            tagEl.className = "ma-tag" + (quote.kind === "live" || quote.kind === "manual" ? " on"
                : quote.kind === "fallback" ? " off" : "");
        }

        if (subEl) {
            if (quote.kind === "live") {
                subEl.textContent = quote.source + " 실시간 · " + fmtKst(state.btcAt) + " KST · " + (BTC_POLL_MS / 1000) + "초마다 갱신";
            } else if (quote.kind === "manual") {
                subEl.textContent = "대시보드 입력값 기준 (자동 동기화 OFF)";
            } else if (quote.kind === "fallback") {
                subEl.textContent = "실시간 연결 끊김 · live.json " + fmtKst(state.live && state.live.updatedAt, true) + " KST 값";
            } else {
                subEl.textContent = "실시간 연결 전 · " + (data.lastDailyDate || "—") + " 종가 기준";
            }
        }

        if (body) {
            body.innerHTML =
                '<tr class="ma-group"><td colspan="3">주봉 SMA<span>주 마감 종가 기준</span></td></tr>' +
                rowsHtml(quote.price);
        }
    }

    // ── 🟠 MVRV Z-Score 카드 ────────────────────────────────
    // ma.json 의 mvrvZ(확정치·기울기)에 위 이동평균선 카드가 쓰는 5초짜리 BTC 현재가를 얹어 추정한다.
    var MVRV_ZONES = [
        { max: 0, label: "역사적 바닥", cls: "mv-zone-floor", color: "#3fb950" },
        { max: 1, label: "저평가", cls: "mv-zone-low", color: "#58a6ff" },
        { max: 3, label: "중립", cls: "mv-zone-mid", color: "#8b949e" },
        { max: Infinity, label: "과열", cls: "mv-zone-hot", color: "#ff4d4d" }
    ];
    var MVRV_DEFAULT_SLOPE = 3.0e-5;

    function mvrvZone(value) {
        if (!Number.isFinite(value)) return null;
        for (var i = 0; i < MVRV_ZONES.length; i++) {
            if (value < MVRV_ZONES[i].max) return MVRV_ZONES[i];
        }
        return MVRV_ZONES[MVRV_ZONES.length - 1];
    }

    function fmtZ(value) {
        if (!Number.isFinite(value)) return "—";
        return (value > 0 ? "+" : "") + value.toFixed(3);
    }

    function fmtSignedPrice(delta) {
        if (!Number.isFinite(delta)) return "—";
        return (delta >= 0 ? "+" : "-") + fmtPrice(Math.abs(delta));
    }

    // Z-Score 구간 색 (카드 상단 추정치와 같은 기준)
    function mvrvZColor(value) {
        if (!Number.isFinite(value)) return "#8b949e";
        if (value < 0) return "#3fb950";
        if (value < 1) return "#58a6ff";
        if (value < 3) return "#e6edf3";
        return "#ff4d4d";
    }

    // ── 날짜별 Z-Score 30일 기록 (숫자만, 오래된 순) ──
    function renderMvrvHistory(mvrv, box, sub) {
        if (!box) return;

        var showDays = Number(mvrv && mvrv.historyShowDays);
        if (!Number.isFinite(showDays) || showDays <= 0) showDays = 30;
        var history = Array.isArray(mvrv && mvrv.history) ? mvrv.history : [];
        var shown = history.slice(-showDays);

        box.textContent = "";
        if (!shown.length) {
            box.innerHTML = '<span class="mv-sub">날짜별 기록이 아직 없습니다.</span>';
            if (sub) sub.textContent = "다음 ma.json 갱신 때 채워집니다.";
            return;
        }

        shown.forEach(function (row, index) {
            var value = Number(row.z);
            var cell = document.createElement("span");
            cell.className = "mv-day";

            var zEl = document.createElement("span");
            zEl.className = "mv-day-z";
            zEl.textContent = fmtZ(value);
            zEl.style.color = mvrvZColor(value);

            var dateEl = document.createElement("span");
            dateEl.className = "mv-day-date";
            dateEl.textContent = String(row.date || "").slice(5);

            cell.appendChild(zEl);
            cell.appendChild(dateEl);

            var prev = index > 0 ? Number(shown[index - 1].z) : NaN;
            cell.title = (row.date || "—") + " · Z " + fmtZ(value) +
                (Number.isFinite(prev) ? " · 전일 대비 " + fmtZ(value - prev) : "");
            box.appendChild(cell);
        });

        if (sub) {
            var first = shown[0];
            var last = shown[shown.length - 1];
            var change = Number(last.z) - Number(first.z);
            sub.textContent = first.date + " ~ " + last.date + " · " + shown.length + "일 · 변동 " + fmtZ(change) +
                (mvrv.carriedOver ? " ⚠️" : "");
        }
    }

    // ── 🟠 MVRV Z-Score 추이 그래프 (30일 / 90일) ──────────────
    function escHtml(value) {
        return String(value == null ? "" : value)
            .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
    }

    // 한국 시각 기준 오늘 날짜 (YYYY-MM-DD)
    function kstToday() {
        try {
            var parts = new Intl.DateTimeFormat("ko-KR", {
                timeZone: "Asia/Seoul", year: "numeric", month: "2-digit", day: "2-digit"
            }).formatToParts(new Date()).reduce(function (acc, part) {
                acc[part.type] = part.value;
                return acc;
            }, {});
            return parts.year + "-" + parts.month + "-" + parts.day;
        } catch (error) {
            return "오늘";
        }
    }

    function mvrvChartStep(span) {
        var raw = span / 4;
        if (!(raw > 0)) return 0.1;
        var pow = Math.pow(10, Math.floor(Math.log(raw) / Math.LN10));
        var frac = raw / pow;
        var nice = frac <= 1 ? 1 : frac <= 2 ? 2 : frac <= 2.5 ? 2.5 : frac <= 5 ? 5 : 10;
        return nice * pow;
    }

    function mvrvTickText(value, step) {
        if (Math.abs(value) < 1e-9) return "0";
        return value.toFixed(step >= 0.5 ? 1 : 2);
    }

    function renderMvrvChartReadout(point) {
        var box = el("mvrvChartReadout");
        if (!box) return;
        box.textContent = "";
        if (!point) {
            box.textContent = "—";
            return;
        }

        var dateEl = document.createElement("span");
        dateEl.className = "mv-ro-date";
        dateEl.textContent = point.date || "—";
        box.appendChild(dateEl);

        var zEl = document.createElement("span");
        zEl.className = "mv-ro-z";
        zEl.textContent = "Z " + fmtZ(point.z);
        zEl.style.color = mvrvZColor(point.z);
        box.appendChild(zEl);

        var zone = mvrvZone(point.z);
        if (zone) {
            var zoneEl = document.createElement("span");
            zoneEl.className = "mv-ro-tag";
            zoneEl.textContent = zone.label;
            zoneEl.style.color = zone.color;
            box.appendChild(zoneEl);
        }
        if (point.live) {
            var liveEl = document.createElement("span");
            liveEl.className = "mv-ro-tag";
            liveEl.textContent = "실시간 추정";
            liveEl.style.color = "#ff9f0a";
            box.appendChild(liveEl);
        } else if (point.isLatest) {
            var latestEl = document.createElement("span");
            latestEl.className = "mv-ro-tag";
            latestEl.textContent = "최신";
            box.appendChild(latestEl);
        }
    }

    // ma.json 의 mvrvZ.history(최대 90일)와 실시간 추정치를 SVG 꺾은선으로 그린다.
    function renderMvrvChart(mvrv, zEst, liveUsable) {
        state.mvrvChartArgs = { mvrv: mvrv, zEst: zEst, liveUsable: liveUsable };
        var svg = el("mvrvChart");
        if (!svg) return;

        var range = state.mvrvRange === 90 ? 90 : 30;
        var history = Array.isArray(mvrv && mvrv.history) ? mvrv.history : [];
        var clean = [];
        history.forEach(function (row) {
            var value = Number(row && row.z);
            if (row && row.date && Number.isFinite(value)) {
                clean.push({ date: String(row.date), z: value });
            }
        });
        var shown = clean.slice(-range);
        var points = shown.map(function (row) {
            return { key: row.date, date: row.date, z: row.z, live: false };
        });

        if (Number.isFinite(zEst)) {
            if (liveUsable) {
                var liveDate = kstToday();
                points.push({ key: liveDate + "|live", date: liveDate, z: Number(zEst), live: true });
            } else if (!points.length) {
                var baseDate = (mvrv && mvrv.date) || "—";
                points.push({ key: baseDate, date: baseDate, z: Number(zEst), live: false });
            }
        }
        points.forEach(function (p, idx) { p.isLatest = idx === points.length - 1; });

        var selIndex = -1;
        if (state.mvrvSelKey) {
            for (var si = 0; si < points.length; si++) {
                if (points[si].key === state.mvrvSelKey) { selIndex = si; break; }
            }
            if (selIndex < 0) state.mvrvSelKey = null;
        }

        var W = Math.round(svg.clientWidth || (svg.parentNode && svg.parentNode.clientWidth) || 320);
        if (!(W > 0)) W = 320;
        var H = Math.round(svg.clientHeight || 170);
        if (!(H > 0)) H = 170;

        if (!points.length) {
            var emptySig = "empty|" + range + "|" + W + "|" + H;
            if (state.mvrvChartSig !== emptySig) {
                state.mvrvChartSig = emptySig;
                svg.setAttribute("viewBox", "0 0 " + W + " " + H);
                svg.innerHTML = '<text x="' + (W / 2).toFixed(1) + '" y="' + (H / 2).toFixed(1) +
                    '" text-anchor="middle" fill="#8b949e" font-size="11">MVRV Z-Score 기록이 아직 없습니다.</text>';
            }
            state.mvrvChartGeom = null;
            renderMvrvChartReadout(null);
            return;
        }

        var sig = range + "|" + W + "|" + H + "|" + selIndex + "|" + points.map(function (p) {
            return p.key + ":" + p.z.toFixed(5);
        }).join(",");
        if (sig === state.mvrvChartSig) {
            renderMvrvChartReadout(points[selIndex >= 0 ? selIndex : points.length - 1]);
            return;
        }
        state.mvrvChartSig = sig;

        var padL = 34, padR = 12, padT = 14, padB = 22;
        var pw = Math.max(40, W - padL - padR);
        var ph = Math.max(30, H - padT - padB);
        var plotBottom = padT + ph;

        var zs = points.map(function (p) { return p.z; }).concat([0]);
        var minZ = Math.min.apply(null, zs);
        var maxZ = Math.max.apply(null, zs);
        var padZ = Math.max(0.05, (maxZ - minZ) * 0.12);
        var yMin = minZ - padZ;
        var yMax = maxZ + padZ;
        var spanZ = (yMax - yMin) || 1;

        function yOf(v) { return padT + (yMax - v) / spanZ * ph; }
        function xOf(i) { return points.length === 1 ? padL + pw / 2 : padL + (i / (points.length - 1)) * pw; }

        var y0 = yOf(0);
        var step = mvrvChartStep(spanZ);
        var tickStart = Math.ceil(yMin / step - 1e-9) * step;
        var gridLines = "";
        var tickTexts = "";
        for (var ti = 0; ti < 12; ti++) {
            var tv = tickStart + ti * step;
            if (tv > yMax + 1e-9) break;
            var ty = yOf(tv);
            if (Math.abs(tv) > 1e-9) {
                gridLines += '<line x1="' + padL + '" y1="' + ty.toFixed(1) + '" x2="' + (padL + pw).toFixed(1) +
                    '" y2="' + ty.toFixed(1) + '" stroke="#21262d" stroke-width="1"/>';
            }
            tickTexts += '<text x="' + (padL - 5) + '" y="' + (ty + 3).toFixed(1) + '" text-anchor="end" fill="#8b949e" font-size="9">' +
                mvrvTickText(tv, step) + '</text>';
        }

        var lowZone = '<rect x="' + padL + '" y="' + y0.toFixed(1) + '" width="' + pw + '" height="' +
            Math.max(0, plotBottom - y0).toFixed(1) + '" fill="rgba(63,185,80,0.12)"/>';
        var zeroLine = '<line x1="' + padL + '" y1="' + y0.toFixed(1) + '" x2="' + (padL + pw).toFixed(1) +
            '" y2="' + y0.toFixed(1) + '" stroke="#8b949e" stroke-width="1" stroke-dasharray="4 3" opacity="0.75"/>';

        var coords = points.map(function (p, idx) {
            return xOf(idx).toFixed(1) + "," + yOf(p.z).toFixed(1);
        });
        var poly = '<polyline points="' + coords.join(" ") +
            '" fill="none" stroke="#ff9f0a" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>';

        var marks = "";
        if (selIndex >= 0) {
            var sx = xOf(selIndex).toFixed(1);
            marks += '<line x1="' + sx + '" y1="' + padT + '" x2="' + sx + '" y2="' + plotBottom +
                '" stroke="#58a6ff" stroke-width="1" opacity="0.6"/>';
        }
        var last = points.length - 1;
        var lastX = xOf(last).toFixed(1);
        var lastY = yOf(points[last].z).toFixed(1);
        var lastColor = mvrvZColor(points[last].z);
        marks += '<circle cx="' + lastX + '" cy="' + lastY + '" r="7" fill="' + lastColor + '" opacity="0.18"/>';
        marks += '<circle cx="' + lastX + '" cy="' + lastY + '" r="4" fill="' + lastColor + '" stroke="#0d1117" stroke-width="1.5"/>';
        if (selIndex >= 0 && selIndex !== last) {
            marks += '<circle cx="' + xOf(selIndex).toFixed(1) + '" cy="' + yOf(points[selIndex].z).toFixed(1) +
                '" r="4" fill="#58a6ff" stroke="#e6edf3" stroke-width="1.5"/>';
        } else if (selIndex === last) {
            marks += '<circle cx="' + lastX + '" cy="' + lastY + '" r="6.5" fill="none" stroke="#58a6ff" stroke-width="1.5" opacity="0.9"/>';
        }

        var labelIdx = [];
        if (points.length <= 4) {
            for (var li = 0; li < points.length; li++) labelIdx.push(li);
        } else {
            [0, Math.round((points.length - 1) / 3), Math.round((points.length - 1) * 2 / 3), points.length - 1].forEach(function (idx) {
                if (labelIdx.indexOf(idx) < 0) labelIdx.push(idx);
            });
        }
        var xLabels = "";
        labelIdx.forEach(function (idx) {
            var p = points[idx];
            var text = p.live ? "실시간" : String(p.date || "").slice(5);
            var anchor = idx === 0 ? "start" : idx === points.length - 1 ? "end" : "middle";
            var lx = idx === 0 ? padL : idx === points.length - 1 ? padL + pw : xOf(idx);
            xLabels += '<text x="' + lx.toFixed(1) + '" y="' + (H - 6) + '" text-anchor="' + anchor +
                '" fill="#8b949e" font-size="9">' + escHtml(text) + '</text>';
        });

        var parts = [];
        parts.push('<defs><clipPath id="mvrvChartClip"><rect x="' + padL + '" y="' + padT + '" width="' + pw + '" height="' + ph + '" rx="6"/></clipPath></defs>');
        parts.push('<rect x="' + padL + '" y="' + padT + '" width="' + pw + '" height="' + ph + '" rx="6" fill="#0d1117" stroke="#30363d" stroke-width="1"/>');
        parts.push('<g clip-path="url(#mvrvChartClip)">' + lowZone + gridLines + poly + '</g>');
        parts.push(marks);
        parts.push(zeroLine);
        parts.push('<text x="' + (padL + pw - 4) + '" y="' + (y0 - 3).toFixed(1) + '" text-anchor="end" fill="#8b949e" font-size="9" opacity="0.85">Z = 0</text>');
        parts.push('<text x="' + (padL + 6) + '" y="' + (plotBottom - 5) + '" fill="#3fb950" font-size="9" opacity="0.8">Z ≤ 0 바닥권</text>');
        parts.push(tickTexts);
        parts.push(xLabels);

        svg.setAttribute("viewBox", "0 0 " + W + " " + H);
        svg.innerHTML = parts.join("");

        state.mvrvChartGeom = {
            svg: svg,
            W: W,
            xs: points.map(function (p, idx) { return xOf(idx); }),
            keys: points.map(function (p) { return p.key; })
        };
        renderMvrvChartReadout(points[selIndex >= 0 ? selIndex : points.length - 1]);
    }

    function mvrvChartPick(clientX) {
        var g = state.mvrvChartGeom;
        if (!g || !g.svg) return;
        var rect = g.svg.getBoundingClientRect();
        if (!rect.width) return;
        var x = (clientX - rect.left) / rect.width * g.W;
        var best = 0, bestD = Infinity;
        for (var i = 0; i < g.xs.length; i++) {
            var d = Math.abs(g.xs[i] - x);
            if (d < bestD) { bestD = d; best = i; }
        }
        var key = g.keys[best];
        if (key === state.mvrvSelKey) return;
        state.mvrvSelKey = key;
        if (state.mvrvChartArgs) {
            renderMvrvChart(state.mvrvChartArgs.mvrv, state.mvrvChartArgs.zEst, state.mvrvChartArgs.liveUsable);
        }
    }

    function updateMvrvRangeButtons() {
        [["mvrvRange30", 30], ["mvrvRange90", 90]].forEach(function (pair) {
            var btn = el(pair[0]);
            if (!btn) return;
            if (state.mvrvRange === pair[1]) btn.classList.add("active");
            else btn.classList.remove("active");
        });
    }

    function setupMvrvChart() {
        var svg = el("mvrvChart");
        if (!svg) return;

        [["mvrvRange30", 30], ["mvrvRange90", 90]].forEach(function (pair) {
            var btn = el(pair[0]);
            if (!btn) return;
            btn.addEventListener("click", function () {
                if (state.mvrvRange === pair[1]) return;
                state.mvrvRange = pair[1];
                state.mvrvSelKey = null;
                updateMvrvRangeButtons();
                if (state.mvrvChartArgs) {
                    renderMvrvChart(state.mvrvChartArgs.mvrv, state.mvrvChartArgs.zEst, state.mvrvChartArgs.liveUsable);
                }
            });
        });

        svg.addEventListener("pointerdown", function (event) {
            state.mvrvPinned = true;
            mvrvChartPick(event.clientX);
        });
        svg.addEventListener("pointermove", function (event) {
            if (event.pointerType === "mouse" || state.mvrvPinned) mvrvChartPick(event.clientX);
        });
        svg.addEventListener("pointerleave", function (event) {
            if (event.pointerType === "mouse") {
                state.mvrvPinned = false;
                if (state.mvrvSelKey !== null) {
                    state.mvrvSelKey = null;
                    if (state.mvrvChartArgs) {
                        renderMvrvChart(state.mvrvChartArgs.mvrv, state.mvrvChartArgs.zEst, state.mvrvChartArgs.liveUsable);
                    }
                }
            }
        });
        svg.addEventListener("pointercancel", function () { state.mvrvPinned = false; });
        document.addEventListener("pointerup", function () { state.mvrvPinned = false; });

        var resizeTimer = null;
        window.addEventListener("resize", function () {
            if (resizeTimer) clearTimeout(resizeTimer);
            resizeTimer = setTimeout(function () {
                if (state.mvrvChartArgs) {
                    renderMvrvChart(state.mvrvChartArgs.mvrv, state.mvrvChartArgs.zEst, state.mvrvChartArgs.liveUsable);
                }
            }, 150);
        });
    }

    // $648.38B 처럼 큰 금액을 짧게 쓴다.
    function fmtUsdB(value) {
        if (!Number.isFinite(value)) return "—";
        var abs = Math.abs(value);
        if (abs >= 1e12) return "$" + (value / 1e12).toFixed(2) + "T";
        if (abs >= 1e9) return "$" + (value / 1e9).toFixed(2) + "B";
        if (abs >= 1e6) return "$" + (value / 1e6).toFixed(2) + "M";
        return fmtPrice(value);
    }

    // 부제 끝의 날짜가 줄 끝에서 "2026-" / "12-04" 처럼 쪼개지지 않게 한 덩어리로 붙인다.
    function setSubWithDate(node, text, date, carriedOver) {
        if (!node) return;
        function esc(value) {
            return String(value == null ? "" : value)
                .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
        }
        var html = esc(text);
        if (date) html += (html ? " · " : "") + '<span style="white-space:nowrap">' + esc(date) + "</span>";
        if (carriedOver) html += " ⚠️";
        node.innerHTML = html;
    }

    function renderMvrv() {
        if (!el("mvrvCard")) return;

        var zValueEl = el("mvrvZValue");
        var zSubEl = el("mvrvZSub");
        var dateBadge = el("mvrvDateBadge");
        var zoneBadge = el("mvrvZoneBadge");
        var confirmedEl = el("mvrvConfirmed");
        var confirmedSubEl = el("mvrvConfirmedSub");
        var realizedEl = el("mvrvRealized");
        var realizedSubEl = el("mvrvRealizedSub");
        var lowsEl = el("mvrvLows");
        var historyEl = el("mvrvHistory");
        var historySubEl = el("mvrvHistorySub");

        var mvrv = state.ma && state.ma.mvrvZ;
        var zScore = mvrv ? Number(mvrv.zScore) : NaN;
        var btcClose = mvrv ? Number(mvrv.btcClose) : NaN;

        if (!mvrv || !Number.isFinite(zScore) || !Number.isFinite(btcClose)) {
            var message = state.maError
                ? "ma.json 을 불러오지 못했습니다."
                : state.ma ? "ma.json 에 mvrvZ 데이터가 없습니다." : "실시간 BTC 가격을 기다리는 중입니다.";
            if (dateBadge) {
                dateBadge.textContent = state.maError ? "ma.json 불러오기 실패" : (state.ma ? "mvrvZ 없음" : "ma.json 확인 중…");
                dateBadge.style.color = state.maError ? "#ff4d4d" : "";
            }
            if (zoneBadge) { zoneBadge.textContent = "—"; zoneBadge.className = "badge"; zoneBadge.style.color = ""; }
            if (zValueEl) zValueEl.textContent = "—";
            if (zSubEl) zSubEl.textContent = message;
            if (confirmedEl) confirmedEl.textContent = "—";
            if (confirmedSubEl) confirmedSubEl.textContent = "—";
            if (realizedEl) realizedEl.textContent = "—";
            if (realizedSubEl) realizedSubEl.textContent = "BTC가 이 가격이면 Z-Score 0";
            if (lowsEl) lowsEl.innerHTML = '<span class="mv-dot">—</span>';
            if (historyEl) historyEl.textContent = "—";
            if (historySubEl) historySubEl.textContent = "날짜별 확정치 · 오래된 순";
            // MVRV 가 비어도 델타 프라이스는 따로 보여 준다.
            renderDeltaPrice(null);
            renderRealizedPrice(null);
            renderMvrvChart(null, NaN, false);
            return;
        }

        var slope = Number(mvrv.slope);
        var usableSlope = Number.isFinite(slope) && slope > 0;
        var realizedPrice = Number(mvrv.realizedPrice);
        var date = mvrv.date || "—";

        // 확정치 (카드 하단 고정값)
        if (dateBadge) {
            dateBadge.textContent = "확정 " + date + " · live 5초 추정" + (mvrv.carriedOver ? " ⚠️" : "");
            dateBadge.style.color = mvrv.carriedOver ? "#ff9f0a" : "";
            dateBadge.title = "mvrvZ 기준일 · 기울기 " + (mvrv.slopeBasis || (usableSlope ? "회귀" : "—"));
        }
        if (confirmedEl) confirmedEl.textContent = fmtZ(zScore);
        if (confirmedSubEl) {
            confirmedSubEl.textContent = "@ " + fmtPrice(btcClose) + " · " + date + " 종가 기준";
        }

        // 실시간 추정치
        var quote = quoteFor("BTC-USD", "btc");
        var livePrice = Number.isFinite(quote.price) && quote.price > 0 ? quote.price : null;
        var liveUsable = livePrice !== null && (quote.kind === "live" || quote.kind === "manual");
        var effectiveSlope = usableSlope ? slope : MVRV_DEFAULT_SLOPE;
        var zEst = zScore;
        if (liveUsable) {
            zEst = zScore + effectiveSlope * (livePrice - btcClose);
        }

        var zone = mvrvZone(zEst);
        if (zValueEl) {
            zValueEl.textContent = fmtZ(zEst);
            zValueEl.style.color = !zone ? "#ff9f0a"
                : zEst < 0 ? "#3fb950"
                : zEst < 1 ? "#58a6ff"
                : zEst < 3 ? "#e6edf3" : "#ff4d4d";
        }
        if (zoneBadge) {
            zoneBadge.textContent = zone ? zone.label : "—";
            zoneBadge.className = "badge" + (zone ? " " + zone.cls : "");
            zoneBadge.style.color = zone ? zone.color : "";
            zoneBadge.title = "< 0 역사적 바닥 · 0~1 저평가 · 1~3 중립 · 3 이상 과열";
        }
        if (zSubEl) {
            if (liveUsable) {
                zSubEl.textContent = quote.source + " " + fmtPrice(livePrice) +
                    " (확정가 " + fmtPrice(btcClose) + " 대비 " + fmtSignedPrice(livePrice - btcClose) + ")" +
                    " · 기울기 " + (usableSlope ? effectiveSlope.toExponential(2) : "기본값") + "/$ · 5초마다 갱신";
            } else if (livePrice !== null) {
                zSubEl.textContent = "실시간 가격 연결 끊김 · live.json " + fmtPrice(livePrice) + " 은 추정에 쓰지 않았습니다";
            } else {
                zSubEl.textContent = "실시간 가격 연결 전 · 확정치 " + date + " 기준으로 표시";
            }
        }

        // 추정 평균 매수단가 (Z = 0 이 되는 BTC 가격)
        if (realizedEl) realizedEl.textContent = Number.isFinite(realizedPrice) ? fmtPrice(realizedPrice) : "—";
        if (realizedSubEl) {
            if (Number.isFinite(realizedPrice) && livePrice !== null && realizedPrice > 0) {
                var above = ((livePrice - realizedPrice) / realizedPrice) * 100;
                realizedSubEl.textContent = "현재가가 이보다 " + (above >= 0 ? "+" : "-") + Math.abs(above).toFixed(1) + "% " +
                    (above >= 0 ? "위" : "아래") + " · Z=0 기준";
            } else {
                realizedSubEl.textContent = "BTC가 이 가격이면 Z-Score 0";
            }
        }

        // 역대 바닥 비교
        if (lowsEl) {
            var lows = Array.isArray(mvrv.historyLows) && mvrv.historyLows.length ? mvrv.historyLows : [
                { label: "2015", z: -0.57 }, { label: "2018", z: -0.47 }, { label: "2022", z: -0.34 }
            ];
            lowsEl.textContent = "";
            lows.forEach(function (low) {
                var lowZ = Number(low.z);
                var dot = document.createElement("span");
                var near = Number.isFinite(lowZ) && Math.abs(zEst - lowZ) < 0.25;
                dot.className = "mv-dot" + (near ? " mv-zone-floor" : "");
                dot.textContent = (low.label || "—") + " " + (Number.isFinite(lowZ) ? lowZ.toFixed(2) : "—");
                dot.title = (low.label || "—") + " 저점 Z-Score";
                lowsEl.appendChild(dot);
            });
        }

        renderDeltaPrice(livePrice);
        renderRealizedPrice(livePrice);
        renderMvrvHistory(mvrv, historyEl, historySubEl);
        renderMvrvChart(mvrv, zEst, liveUsable);
    }

    // 실현가격 (Realized Price = 실현시총액 ÷ 유통량) — ma.json 의 deltaPrice.realizedPrice 를 쓴다.
    function renderRealizedPrice(livePrice) {
        var valEl = el("realizedPriceVal");
        var subEl = el("realizedPriceSub");
        if (!valEl && !subEl) return;

        var dp = state.ma && state.ma.deltaPrice;
        var realizedCap = dp ? Number(dp.realizedCap) : NaN;
        var supply = dp ? Number(dp.supply) : NaN;
        var price = dp ? Number(dp.realizedPrice) : NaN;

        // 실현가격이 저장되기 전 ma.json 이면 실현시총액 ÷ 유통량으로 바로 계산한다.
        if (!Number.isFinite(price) && Number.isFinite(realizedCap) && Number.isFinite(supply) && supply > 0) {
            price = realizedCap / supply;
        }

        if (!dp || !Number.isFinite(price) || price <= 0) {
            if (valEl) { valEl.textContent = "—"; valEl.style.color = "#e6edf3"; }
            if (subEl) {
                subEl.textContent = state.maError ? "ma.json 을 불러오지 못했습니다."
                    : state.ma ? "ma.json 에 실현가격 데이터가 없습니다." : "ma.json 확인 중…";
                subEl.style.color = "";
            }
            return;
        }

        if (valEl) {
            valEl.textContent = fmtPrice(price);
            // 현재가가 실현가격(온체인 평균 매수단가) 아래면 초록으로 짚어 준다.
            valEl.style.color = Number.isFinite(livePrice) && livePrice <= price ? "#3fb950" : "#e6edf3";
            valEl.title = dp.realizedDefinition || "Realized Price = 실현시총액 ÷ 유통량";
        }
        if (subEl) {
            var bits = [];
            if (Number.isFinite(livePrice) && livePrice > 0) {
                var gap = ((livePrice - price) / price) * 100;
                bits.push("현재가 대비 " + (gap > 0 ? "+" : "") + gap.toFixed(1) + "%");
            }
            bits.push("실현시총액 " + fmtUsdB(realizedCap) + " ÷ " +
                (Number.isFinite(supply) ? supply.toLocaleString("en-US") : "—") + " BTC");
            setSubWithDate(subEl, bits.join(" · "), dp.date, dp.carriedOver);
            subEl.title = dp.realizedDefinition || "";
            subEl.style.color = dp.carriedOver ? "#ff9f0a" : "";
        }
    }

    // 델타 프라이스 (Realized Price − 누적 평균) — ma.json 의 deltaPrice 만 쓴다.
    // 산식: 실현가격 − AVG(실현가격) (2010-07-18 이후 일별 실현가격 누적 평균, BGeometrics 변형)
    function renderDeltaPrice(livePrice) {
        var deltaValEl = el("deltaPriceVal");
        var deltaSubEl = el("deltaPriceSub");
        if (!deltaValEl && !deltaSubEl) return;

        var dp = state.ma && state.ma.deltaPrice;
        var deltaPrice = dp ? Number(dp.deltaPrice) : NaN;

        // 누적 평균이 없어 deltaPrice 가 빠진 ma.json 이면 실현가격·평균으로 바로 계산한다.
        if (dp && !Number.isFinite(deltaPrice)) {
            var rp = Number(dp.realizedPrice);
            var avgRp = Number(dp.avgRealizedPrice);
            if (Number.isFinite(rp) && Number.isFinite(avgRp)) deltaPrice = rp - avgRp;
        }

        if (!dp || !Number.isFinite(deltaPrice)) {
            if (deltaValEl) { deltaValEl.textContent = "—"; deltaValEl.style.color = "#ff9f0a"; }
            if (deltaSubEl) {
                deltaSubEl.textContent = state.maError ? "ma.json 을 불러오지 못했습니다."
                    : state.ma ? "ma.json 에 deltaPrice 데이터가 없습니다." : "ma.json 확인 중…";
            }
            return;
        }

        if (deltaValEl) {
            deltaValEl.textContent = deltaPrice < 0
                ? "−" + fmtPrice(Math.abs(deltaPrice))
                : fmtPrice(deltaPrice);
            // 현재가가 델타 프라이스(사이클 바닥권) 아래면 초록으로 짚어 준다.
            deltaValEl.style.color = Number.isFinite(livePrice) && livePrice <= deltaPrice ? "#3fb950" : "#ff9f0a";
            deltaValEl.title = dp.definition || "Delta Price = Realized Price − AVG(Realized Price)";
        }
        if (deltaSubEl) {
            var bits = [];
            // 산식 그대로: 실현가격 − 누적 평균
            var realized = Number(dp.realizedPrice);
            var avgRealized = Number(dp.avgRealizedPrice);
            if (Number.isFinite(realized) && Number.isFinite(avgRealized)) {
                bits.push("실현가격 " + fmtPrice(realized) + " − 누적평균 " + fmtPrice(avgRealized));
            }
            if (Number.isFinite(livePrice) && livePrice > 0 && deltaPrice > 0) {
                bits.push("현재가 대비 " + fmtGap(((livePrice - deltaPrice) / deltaPrice) * 100));
            }
            setSubWithDate(deltaSubEl, bits.join(" · "), dp.date, dp.carriedOver);
            deltaSubEl.title = dp.definition || "";
            deltaSubEl.style.color = dp.carriedOver ? "#ff9f0a" : "";
        }
    }

    // ── 😱 공포·탐욕 지수 카드 ────────────────────────────────
    // ma.json 의 fearGreed (CoinMarketCap · Alternative.me 일별 값) 만 쓴다.
    function fgColor(score) {
        if (!Number.isFinite(score)) return "#8b949e";
        if (score < 25) return "#ff4d4d";
        if (score < 45) return "#ff9f0a";
        if (score < 55) return "#8b949e";
        if (score < 75) return "#58a6ff";
        return "#3fb950";
    }

    function fmtDelta(delta) {
        if (!Number.isFinite(delta)) return "—";
        return (delta > 0 ? "+" : delta < 0 ? "−" : "±") + Math.abs(delta);
    }

    function fgSourceText(item, withDate) {
        if (!item) return "—";
        var parts = [];
        if (item.label) parts.push(item.label);
        if (Number.isFinite(Number(item.change))) {
            parts.push("전일 " + (item.prev ? item.prev.score : "—") + " 대비 " + fmtDelta(Number(item.change)));
        } else if (item.prev) {
            parts.push("전일 " + item.prev.score);
        }
        if (withDate && item.date) parts.push(item.date + " 기준");
        return parts.join(" · ");
    }

    function renderFearGreed() {
        if (!el("fearGreedCard")) return;

        var bigEl = el("fgCmcBig");
        var bigSubEl = el("fgCmcSub");
        var dateBadge = el("fgDateBadge");
        var zoneBadge = el("fgZoneBadge");
        var cmcValEl = el("fgCmcVal");
        var cmcSubEl = el("fgCmcItemSub");
        var altValEl = el("fgAltVal");
        var altSubEl = el("fgAltSub");
        var trendEl = el("fgTrend");
        var trendSubEl = el("fgTrendSub");

        var fg = state.ma && state.ma.fearGreed;
        var cmc = fg && fg.cmc ? fg.cmc : null;
        var alt = fg && fg.alternative ? fg.alternative : null;

        if (!cmc && !alt) {
            var message = state.maError
                ? "ma.json 을 불러오지 못했습니다."
                : state.ma ? "ma.json 에 fearGreed 데이터가 없습니다." : "ma.json 확인 중…";
            if (dateBadge) { dateBadge.textContent = "공포·탐욕 지수 없음"; dateBadge.style.color = state.maError ? "#ff4d4d" : ""; }
            if (zoneBadge) { zoneBadge.textContent = "—"; zoneBadge.style.color = ""; }
            if (bigEl) bigEl.textContent = "—";
            if (bigSubEl) bigSubEl.textContent = message;
            if (cmcValEl) cmcValEl.textContent = "—";
            if (cmcSubEl) cmcSubEl.textContent = "—";
            if (altValEl) altValEl.textContent = "—";
            if (altSubEl) altSubEl.textContent = "—";
            if (trendEl) trendEl.textContent = "—";
            if (trendSubEl) trendSubEl.textContent = "최근 흐름 없음";
            return;
        }

        // 대표 수치: CoinMarketCap 우선 (한쪽만 있으면 있는 쪽)
        var main = cmc || alt;
        var mainScore = Number(main.score);
        var mainName = cmc ? "CoinMarketCap" : "Alternative.me";

        if (dateBadge) {
            dateBadge.textContent = (main.date || "—") + " 기준" + (main.carriedOver ? " ⚠️" : "");
            dateBadge.style.color = main.carriedOver ? "#ff9f0a" : "";
            dateBadge.title = "ma.json 매일 갱신 · 데이터 " + (fg.source || "CoinMarketCap · Alternative.me");
        }
        if (zoneBadge) {
            zoneBadge.textContent = main.label || "—";
            zoneBadge.style.color = fgColor(mainScore);
        }
        if (bigEl) {
            bigEl.textContent = Number.isFinite(mainScore) ? String(mainScore) : "—";
            bigEl.style.color = fgColor(mainScore);
        }
        if (bigSubEl) {
            bigSubEl.textContent = mainName + " " + fgSourceText(main, true) +
                " · 0 극단적 공포 ~ 100 극단적 탐욕";
        }

        if (cmcValEl) {
            var cmcScore = cmc ? Number(cmc.score) : NaN;
            cmcValEl.textContent = cmc ? (Number.isFinite(cmcScore) ? String(cmcScore) : "—") : "—";
            cmcValEl.style.color = fgColor(cmcScore);
        }
        if (cmcSubEl) {
            if (cmc) {
                var extras = [];
                if (cmc.weekAgo) extras.push("1주 전 " + cmc.weekAgo.score);
                if (cmc.monthAgo) extras.push("1달 전 " + cmc.monthAgo.score);
                cmcSubEl.textContent = fgSourceText(cmc, false) + (extras.length ? " · " + extras.join(" · ") : "");
            } else {
                cmcSubEl.textContent = "이번 갱신에서 받지 못했습니다";
            }
        }

        if (altValEl) {
            var altScore = alt ? Number(alt.score) : NaN;
            altValEl.textContent = alt ? (Number.isFinite(altScore) ? String(altScore) : "—") : "—";
            altValEl.style.color = fgColor(altScore);
        }
        if (altSubEl) {
            altSubEl.textContent = alt ? fgSourceText(alt, true) : "이번 갱신에서 받지 못했습니다";
        }

        if (trendEl) {
            trendEl.textContent = "";
            var last7 = cmc && Array.isArray(cmc.last7) ? cmc.last7 : [];
            if (!last7.length) {
                trendEl.textContent = "—";
            } else {
                last7.forEach(function (row) {
                    var dot = document.createElement("span");
                    var score = Number(row.score);
                    dot.className = "mv-dot";
                    dot.textContent = Number.isFinite(score) ? String(score) : "—";
                    dot.style.color = fgColor(score);
                    dot.title = (row.date || "—") + " · " + (Number.isFinite(score) ? score + "점" : "—");
                    trendEl.appendChild(dot);
                });
            }
        }
        if (trendSubEl) {
            var last7rows = cmc && Array.isArray(cmc.last7) ? cmc.last7 : [];
            if (last7rows.length > 1) {
                trendSubEl.textContent = last7rows[0].date + " ~ " + last7rows[last7rows.length - 1].date + " (오래된 순)";
            } else {
                trendSubEl.textContent = "최근 7일 점수";
            }
        }
    }

    // ── 🌪️ BTC 변동성 지수 (DVOL) 카드 ──────────────────────────
    // ma.json 의 dvol (Deribit DVOL 일별 값) 만 쓴다. 표시 전용 참고 지표(점수 미반영).
    // 5단계 구간 경계 45·65·80 은 DVOL 백테스트 구간과 같다.
    var DVOL_ZONES = [
        { level: 1, label: "매우 낮음", range: "<40", color: "#3fb950" },
        { level: 2, label: "낮음", range: "40~45", color: "#58a6ff" },
        { level: 3, label: "보통", range: "45~65", color: "#ffd60a" },
        { level: 4, label: "높음", range: "65~80", color: "#ff9f0a" },
        { level: 5, label: "극단", range: "≥80", color: "#ff453a" }
    ];

    function dvolZoneOf(value) {
        if (!Number.isFinite(value)) return null;
        if (value < 40) return DVOL_ZONES[0];
        if (value < 45) return DVOL_ZONES[1];
        if (value < 65) return DVOL_ZONES[2];
        if (value < 80) return DVOL_ZONES[3];
        return DVOL_ZONES[4];
    }

    function dvolGaugeHtml(level) {
        var out = "";
        DVOL_ZONES.forEach(function (z) {
            var cls = "dv-seg" + (level && z.level <= level ? " on" : "") + (level === z.level ? " cur" : "");
            out += '<div class="' + cls + '" style="color:' + z.color + '">' +
                '<i></i><span>' + z.label + '</span><b>' + z.range + '</b></div>';
        });
        return out;
    }

    function renderDvol() {
        if (!el("dvolCard")) return;

        var bigEl = el("dvBig");
        var subEl = el("dvSub");
        var dateBadge = el("dvDateBadge");
        var zoneBadge = el("dvZoneBadge");
        var gaugeEl = el("dvGauge");
        var pctAllEl = el("dvPctAllVal");
        var pctAllSubEl = el("dvPctAllSub");
        var chgEl = el("dvChg7Val");
        var chgSubEl = el("dvChg7Sub");
        var rangeEl = el("dvRangeVal");
        var rangeSubEl = el("dvRangeSub");

        var dv = state.ma && state.ma.dvol;
        var close = dv ? Number(dv.close) : NaN;

        if (!dv || !Number.isFinite(close)) {
            var message = state.maError
                ? "ma.json 을 불러오지 못했습니다."
                : state.ma ? "ma.json 에 dvol 데이터가 없습니다." : "ma.json 확인 중…";
            if (dateBadge) { dateBadge.textContent = "DVOL 없음"; dateBadge.style.color = state.maError ? "#ff4d4d" : ""; }
            if (zoneBadge) { zoneBadge.textContent = "—"; zoneBadge.style.color = ""; }
            if (bigEl) { bigEl.textContent = "—"; bigEl.style.color = "#8b949e"; }
            if (subEl) subEl.textContent = message;
            if (gaugeEl) { gaugeEl.innerHTML = dvolGaugeHtml(0); gaugeEl.setAttribute("aria-label", "DVOL 5단계 게이지"); }
            if (pctAllEl) pctAllEl.textContent = "—";
            if (pctAllSubEl) pctAllSubEl.textContent = "전체 기간 중 현재값 이하인 날의 비율";
            if (chgEl) { chgEl.textContent = "—"; chgEl.style.color = "#e6edf3"; }
            if (chgSubEl) chgSubEl.textContent = "7일 전 대비";
            if (rangeEl) rangeEl.textContent = "—";
            if (rangeSubEl) rangeSubEl.textContent = "최근 1년 최저 ~ 최고";
            return;
        }

        var zone = dvolZoneOf(close);
        var level = zone.level;
        var pct1y = Number(dv.pctile1y);
        var pctAll = Number(dv.pctileAll);
        var chg7 = Number(dv.chg7Pct);

        if (dateBadge) {
            dateBadge.textContent = (dv.date || "—") + " 기준" + (dv.carriedOver ? " ⚠️" : "");
            dateBadge.style.color = dv.carriedOver ? "#ff9f0a" : "";
            dateBadge.title = "ma.json 매일 갱신 · 데이터 " + (dv.source || "Deribit DVOL");
        }
        if (zoneBadge) {
            zoneBadge.textContent = zone.label + " · " + level + "/5";
            zoneBadge.style.color = zone.color;
        }
        if (bigEl) {
            bigEl.textContent = close.toFixed(1);
            bigEl.style.color = zone.color;
        }
        if (subEl) {
            var bits = [zone.label + " 구간 (" + zone.range + ")"];
            if (Number.isFinite(pct1y)) bits.push("1년 백분위 " + Math.round(pct1y) + "%");
            subEl.textContent = bits.join(" · ");
        }
        if (gaugeEl) {
            gaugeEl.innerHTML = dvolGaugeHtml(level);
            gaugeEl.setAttribute(
                "aria-label",
                "DVOL 5단계 게이지 " + level + "/5 " + zone.label + " — " + close.toFixed(1) +
                (Number.isFinite(pct1y) ? ", 1년 백분위 " + Math.round(pct1y) + "%" : "")
            );
        }

        if (pctAllEl) pctAllEl.textContent = Number.isFinite(pctAll) ? pctAll.toFixed(1) + "%" : "—";
        if (pctAllSubEl) {
            pctAllSubEl.textContent = dv.historyFrom
                ? dv.historyFrom + " 이후 " + Number(dv.historyDays).toLocaleString("en-US") + "일 중"
                : "전체 기간 중 현재값 이하인 날의 비율";
        }

        if (chgEl) {
            if (Number.isFinite(chg7)) {
                chgEl.textContent = (chg7 > 0 ? "▲ +" : chg7 < 0 ? "▼ " : "± ") + chg7.toFixed(1) + "%";
                chgEl.style.color = chg7 > 0 ? "#ff9f0a" : chg7 < 0 ? "#58a6ff" : "#8b949e";
            } else {
                chgEl.textContent = "—";
                chgEl.style.color = "#e6edf3";
            }
        }
        if (chgSubEl) {
            chgSubEl.textContent = dv.chg7From
                ? "7일 전 " + String(dv.chg7From.date).slice(5) + " " + Number(dv.chg7From.close).toFixed(1) + " → " + close.toFixed(1)
                : "7일 전 대비";
        }

        var yearLow = Number(dv.yearLow);
        var yearHigh = Number(dv.yearHigh);
        if (rangeEl) {
            rangeEl.textContent = Number.isFinite(yearLow) && Number.isFinite(yearHigh)
                ? yearLow.toFixed(1) + " ~ " + yearHigh.toFixed(1) : "—";
        }
        if (rangeSubEl) rangeSubEl.textContent = "최근 1년 최저 ~ 최고";
    }

    // ── ⛽ BTC 펀딩비·레버리지 카드 ──────────────────────────────
    // ma.json 의 funding (OKX 8h 펀딩 · Binance 공개 아카이브 OI/L/S) 만 쓴다. 표시 전용 참고 지표(점수 미반영).
    // 5단계는 역방향: 1 극단 롱과열 ↔ 3 중립 ↔ 5 항복/바닥 체크 — 경계는 2020~ Binance 일 합계 분포의 정적 분위수.
    var FUNDING_ZONES = [
        { level: 1, label: "극단 롱과열", range: "≥+0.134", full: "≥+0.134", color: "#ff453a" },
        { level: 2, label: "롱과열", range: "+0.030~", full: "+0.030~0.134", color: "#ff9f0a" },
        { level: 3, label: "중립", range: "+0.008~", full: "+0.008~0.030", color: "#ffd60a" },
        { level: 4, label: "숏 우위", range: "−0.010~", full: "−0.010~+0.008", color: "#58a6ff" },
        { level: 5, label: "항복/바닥", range: "<−0.010", full: "<−0.010", color: "#3fb950" }
    ];

    function fundingZoneOf(level) {
        var found = null;
        FUNDING_ZONES.forEach(function (z) { if (z.level === level) found = z; });
        return found;
    }

    function fundingGaugeHtml(level) {
        var out = "";
        FUNDING_ZONES.forEach(function (z) {
            var cls = "fd-seg" + (level === z.level ? " on cur" : "");
            out += '<div class="' + cls + '" style="color:' + z.color + '">' +
                '<i></i><span>' + z.label + '</span><b>' + z.range + '</b></div>';
        });
        return out;
    }

    function fmtSignedPct(value, digits) {
        if (!Number.isFinite(value)) return "—";
        var sign = value > 0 ? "+" : "";
        return sign + value.toFixed(digits) + "%";
    }

    function renderFunding() {
        if (!el("fundingCard")) return;

        var bigEl = el("fdBig");
        var subEl = el("fdSub");
        var dateBadge = el("fdDateBadge");
        var zoneBadge = el("fdZoneBadge");
        var gaugeEl = el("fdGauge");
        var last8hEl = el("fdLast8hVal");
        var last8hSubEl = el("fdLast8hSub");
        var dailyEl = el("fdDailyVal");
        var dailySubEl = el("fdDailySub");
        var pctEl = el("fdPctVal");
        var pctSubEl = el("fdPctSub");
        var chg7El = el("fdChg7Val");
        var chg7SubEl = el("fdChg7Sub");
        var oiEl = el("fdOiVal");
        var oiSubEl = el("fdOiSub");
        var lsrEl = el("fdLsrVal");
        var lsrSubEl = el("fdLsrSub");

        var fd = state.ma && state.ma.funding;
        var daily = fd ? Number(fd.dailyPct) : NaN;

        if (!fd || !Number.isFinite(daily)) {
            var message = state.maError
                ? "ma.json 을 불러오지 못했습니다."
                : state.ma ? "ma.json 에 funding 데이터가 없습니다." : "ma.json 확인 중…";
            if (dateBadge) { dateBadge.textContent = "펀딩비 없음"; dateBadge.style.color = state.maError ? "#ff4d4d" : ""; }
            if (zoneBadge) { zoneBadge.textContent = "—"; zoneBadge.style.color = ""; }
            if (bigEl) { bigEl.textContent = "—"; bigEl.style.color = "#8b949e"; }
            if (subEl) subEl.textContent = message;
            if (gaugeEl) { gaugeEl.innerHTML = fundingGaugeHtml(0); gaugeEl.setAttribute("aria-label", "펀딩비 5단계 게이지"); }
            [last8hEl, dailyEl, pctEl, chg7El, oiEl, lsrEl].forEach(function (node) {
                if (node) { node.textContent = "—"; node.style.color = "#e6edf3"; }
            });
            if (last8hSubEl) last8hSubEl.textContent = "최근 정산";
            if (dailySubEl) dailySubEl.textContent = "8h × 3회 합";
            if (pctSubEl) pctSubEl.textContent = "최근 90일 중 현재값 이하 비율";
            if (chg7SubEl) chg7SubEl.textContent = "최근 7일 합";
            if (oiSubEl) oiSubEl.textContent = "—";
            if (lsrSubEl) lsrSubEl.textContent = "—";
            return;
        }

        var level = Number(fd.zoneLevel);
        var zone = fundingZoneOf(level) || FUNDING_ZONES[2];
        var last8h = Number(fd.last8hPct);
        var pctile = Number(fd.pctile90d);
        var chg7 = Number(fd.chg7);
        var oiUsd = Number(fd.oiUsd);
        var oiChg = Number(fd.oiChg7Pct);
        var lsr = Number(fd.lsr);

        if (dateBadge) {
            dateBadge.textContent = (fd.date || "—") + " 기준" + (fd.carriedOver ? " ⚠️" : "");
            dateBadge.style.color = fd.carriedOver ? "#ff9f0a" : "";
            dateBadge.title = "ma.json 매일 갱신 · " + (fd.source || "OKX · Binance");
        }
        if (zoneBadge) {
            zoneBadge.textContent = (fd.zone || zone.label) + " · " + level + "/5";
            zoneBadge.style.color = zone.color;
        }
        if (bigEl) {
            bigEl.textContent = fmtSignedPct(daily, 4);
            bigEl.style.color = zone.color;
        }
        if (subEl) {
            var bits = ["일 합계 (24h)", (fd.zone || zone.label) + " 구간 (" + zone.full + " %/일)"];
            if (Number.isFinite(pctile)) bits.push("90일 백분위 " + Math.round(pctile) + "%");
            subEl.textContent = bits.join(" · ");
        }
        if (gaugeEl) {
            gaugeEl.innerHTML = fundingGaugeHtml(level);
            gaugeEl.setAttribute(
                "aria-label",
                "펀딩비 5단계 게이지 " + level + "/5 " + (fd.zone || zone.label) +
                " — 일 합계 " + fmtSignedPct(daily, 4)
            );
        }

        var signColor = function (value) {
            if (!Number.isFinite(value)) return "#e6edf3";
            if (value > 0) return "#ff9f0a";
            if (value < 0) return "#58a6ff";
            return "#8b949e";
        };

        if (last8hEl) {
            last8hEl.textContent = fmtSignedPct(last8h, 4);
            last8hEl.style.color = signColor(last8h);
        }
        if (last8hSubEl) {
            last8hSubEl.textContent = (fd.date ? String(fd.date).slice(5) + " " : "") + "정산 확정";
        }
        if (dailyEl) {
            dailyEl.textContent = fmtSignedPct(daily, 4);
            dailyEl.style.color = zone.color;
        }
        if (dailySubEl) dailySubEl.textContent = "8h × 3회(24h) 합";
        if (pctEl) pctEl.textContent = Number.isFinite(pctile) ? pctile.toFixed(1) + "%" : "—";
        if (pctSubEl) {
            pctSubEl.textContent = fd.historyFrom
                ? "최근 90일 · " + String(fd.historyFrom).slice(5) + "~"
                : "최근 90일 중 현재값 이하 비율";
        }
        if (chg7El) {
            chg7El.textContent = fmtSignedPct(chg7, 4);
            chg7El.style.color = signColor(chg7);
        }
        if (chg7SubEl) chg7SubEl.textContent = "최근 7일(8h×21) 누적";

        if (oiEl) {
            oiEl.textContent = Number.isFinite(oiUsd) && oiUsd > 0 ? "$" + (oiUsd / 1e9).toFixed(2) + "B" : "—";
            oiEl.style.color = "#e6edf3";
        }
        if (oiSubEl) {
            var oiBits = [];
            if (Number.isFinite(oiChg)) {
                oiBits.push("7일 " + (oiChg > 0 ? "▲ +" : oiChg < 0 ? "▼ " : "± ") + oiChg.toFixed(1) + "%");
            }
            if (fd.oiDate) oiBits.push(String(fd.oiDate).slice(5) + " 기준");
            oiSubEl.textContent = oiBits.length ? oiBits.join(" · ") : "—";
            oiSubEl.style.color = signColor(oiChg);
        }
        if (lsrEl) {
            lsrEl.textContent = Number.isFinite(lsr) && lsr > 0 ? lsr.toFixed(2) : "—";
            lsrEl.style.color = "#e6edf3";
        }
        if (lsrSubEl) lsrSubEl.textContent = fd.lsrBasis ? fd.lsrBasis : "롱 ÷ 숏";
    }

    function renderBadge() {
        var badge = el("maUpdatedBadge");
        if (!badge) return;
        if (!state.ma) {
            badge.textContent = state.maError ? "ma.json 불러오기 실패" : "ma.json 확인 중…";
            badge.style.color = state.maError ? "#ff4d4d" : "";
            return;
        }
        var age = hoursSince(state.ma.updatedAt);
        var stale = age !== null && age > STALE_HOURS;
        badge.textContent = "ma.json " + fmtKst(state.ma.updatedAt, true) + " 갱신" +
            (age !== null ? " · " + fmtAge(age) : "") + (stale ? " ⚠️" : "");
        badge.style.color = stale ? "#ff9f0a" : "";
        var btc = state.ma.symbols["BTC-USD"] || {};
        badge.title = "확정 일봉: BTC " + (btc.lastDailyDate || "—");
    }

    function render() {
        if (!state.ma) {
            renderBadge();
            var btcBody = el("maBtcBody");
            var message = state.maError ? "ma.json 을 불러오지 못했습니다." : "불러오는 중…";
            if (btcBody) btcBody.innerHTML = '<tr><td colspan="3" class="ma-loading">' + message + '</td></tr>';
            renderMvrv();
            renderFearGreed();
            renderDvol();
            renderFunding();
            return;
        }
        renderBadge();
        renderSymbol();
        renderMvrv();
        renderFearGreed();
        renderDvol();
        renderFunding();
    }

    // ── 주기 실행 ──────────────────────────────────────────
    function startTimers() {
        setInterval(function () {
            if (document.hidden) return;
            pollBtc();
        }, BTC_POLL_MS);

        setInterval(function () {
            if (document.hidden) return;
            loadLive();
        }, LIVE_POLL_MS);

        setInterval(function () {
            if (document.hidden) return;
            loadMa();
        }, MA_RELOAD_MS);

        document.addEventListener("visibilitychange", function () {
            if (document.hidden) return;
            pollBtc();
            loadLive();
        });

        // 입력칸을 직접 고치거나(수동 모드) 자동 동기화를 다시 켜면 바로 반영한다.
        ["btcPrice", "autoSyncToggle"].forEach(function (id) {
            var node = el(id);
            if (!node) return;
            node.addEventListener(node.type === "checkbox" ? "change" : "input", function () {
                render();
            });
        });
    }

    async function init() {
        await loadMa();
        await Promise.all([pollBtc(), loadLive()]);
        render();
        startTimers();
    }

    setupMvrvChart();
    init();
})();
