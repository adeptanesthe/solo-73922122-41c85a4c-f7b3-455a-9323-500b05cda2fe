const $ = (id) => document.getElementById(id);

let currentState = null;
let scenarios = [];
let toastTimer = null;
let scenarioRunning = false;

const SIDE_LABEL = { buy: "买入", sell: "卖出" };
const TYPE_LABEL = { limit: "普通限价", iceberg: "冰山", fok: "FOK" };
const STATUS_LABEL = {
  open: "排队中",
  partially_filled: "部分成交",
  filled: "已成交",
  cancelled: "已撤销",
};

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  }[ch]));
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

// Read an arbitrary-precision positive integer from a text input.  The value
// is validated with BigInt instead of Number so integers above
// Number.MAX_SAFE_INTEGER (2^53 - 1) are never rounded.  On success the
// normalized decimal string is returned, matching what the engine accepts.
function readPositiveInteger(input, label) {
  const text = input.value.trim().replace(/,/g, "");
  if (!/^[0-9]+$/.test(text)) {
    throw new Error(`${label}必须是正整数`);
  }
  let value;
  try {
    value = BigInt(text);
  } catch (_error) {
    throw new Error(`${label}必须是正整数`);
  }
  if (value <= 0n) {
    throw new Error(`${label}必须大于 0`);
  }
  return value.toString();
}

// Subtract two integer values that may arrive as big-integer decimal strings.
function integerSubtract(minuend, subtrahend) {
  return (BigInt(minuend) - BigInt(subtrahend)).toString();
}

async function api(path, options = {}) {
  // Ask the API to encode integers beyond the JavaScript safe range as
  // decimal strings so values above Number.MAX_SAFE_INTEGER survive intact.
  const url = path.startsWith("/api/")
    ? `${path}${path.includes("?") ? "&" : "?"}bigint=string`
    : path;
  const response = await fetch(url, {
    ...options,
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
  });

  let data = null;
  try {
    data = await response.json();
  } catch (_error) {
    data = null;
  }

  if (!response.ok) {
    throw new Error(data?.error || `请求失败（HTTP ${response.status}）`);
  }
  return data;
}

function showToast(message, variant = "") {
  const toast = $("toast");
  toast.textContent = message;
  toast.className = `toast ${variant}`.trim();
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.classList.add("hidden"), 3600);
}

function showFormAlert(elementId, message) {
  const element = $(elementId);
  element.textContent = message;
  element.classList.remove("hidden");
}

function clearFormAlerts() {
  $("form-error").classList.add("hidden");
  $("form-success").classList.add("hidden");
  $("form-error").textContent = "";
  $("form-success").textContent = "";
}

async function refreshState() {
  currentState = await api("/api/state");
  renderAll();
}

function renderAll() {
  if (!currentState) return;
  renderStats(currentState);
  renderTrades(currentState.trades);
  renderOrders(currentState.orders);
  renderBook(currentState.book);
  renderEvents(currentState.events);
}

function renderStats(state) {
  const { stats } = state;
  $("stat-best-bid").textContent = stats.best_bid ?? "—";
  $("stat-best-ask").textContent = stats.best_ask ?? "—";
  $("stat-spread").textContent = stats.spread ?? "—";
  $("stat-trades").textContent = stats.trade_count;
  $("stat-open").textContent = stats.open_order_count;
  $("stat-orders").textContent = stats.order_count;
}

function renderTrades(trades) {
  const body = $("trades-body");
  if (!trades.length) {
    body.innerHTML = '<tr><td colspan="6" class="empty-row">暂无成交。运行样例或提交订单开始撮合。</td></tr>';
    return;
  }

  body.innerHTML = trades
    .map((trade) => {
      const takerIsBuy = trade.taker_order_id === trade.buy_order_id;
      return `
        <tr>
          <td><strong>${esc(trade.trade_id)}</strong></td>
          <td><span class="id-link buy-text">${esc(trade.buy_order_id)}</span></td>
          <td><span class="id-link sell-text">${esc(trade.sell_order_id)}</span></td>
          <td class="num"><strong>${esc(trade.price)}</strong></td>
          <td class="num"><strong>${esc(trade.quantity)}</strong></td>
          <td><span class="type-badge">${takerIsBuy ? "吃单：买方" : "吃单：卖方"}</span></td>
        </tr>
      `;
    })
    .join("");
}

function canCancel(order) {
  return ["open", "partially_filled"].includes(order.status);
}

function renderOrders(orders) {
  const body = $("orders-body");
  if (!orders.length) {
    body.innerHTML = '<tr><td colspan="9" class="empty-row">暂无订单。</td></tr>';
    return;
  }

  body.innerHTML = orders
    .slice()
    .reverse()
    .map((order) => {
      const sideClass = order.side === "buy" ? "side-buy" : "side-sell";
      const typeClass =
        order.order_type === "iceberg" ? "type-iceberg" : order.order_type === "fok" ? "type-fok" : "";
      return `
        <tr class="${order.status === "cancelled" ? "row-cancelled" : ""}">
          <td><strong class="id-link">${esc(order.id)}</strong></td>
          <td><span class="side-badge ${sideClass}">${esc(SIDE_LABEL[order.side] || order.side)}</span></td>
          <td><span class="type-badge ${typeClass}">${esc(TYPE_LABEL[order.order_type] || order.order_type)}</span></td>
          <td class="num">${esc(order.price)}</td>
          <td class="num">${esc(order.quantity)}</td>
          <td class="num">${esc(order.filled_quantity)}</td>
          <td class="num">
            <strong>${esc(order.remaining_quantity)}</strong>
            <div class="muted">显 ${esc(order.visible_quantity)} · 藏 ${esc(order.hidden_quantity)}</div>
          </td>
          <td><span class="status-badge status-${esc(order.status)}">${esc(STATUS_LABEL[order.status] || order.status)}</span></td>
          <td>${
            canCancel(order)
              ? `<button class="cancel-x" data-cancel-order="${esc(order.id)}" title="撤销 ${esc(order.id)}">×</button>`
              : ""
          }</td>
        </tr>
      `;
    })
    .join("");
}

function queueChip(entry) {
  const iceberg = entry.order_type === "iceberg";
  const cancel = ["open", "partially_filled"].includes(entry.status)
    ? `<button class="chip-cancel" data-cancel-order="${esc(entry.order_id)}" title="撤单">×</button>`
    : "";
  return `
    <span class="queue-chip ${iceberg ? "iceberg" : ""}" title="总余量 ${esc(entry.remaining_quantity)}，当前可见 ${esc(entry.visible_quantity)}，隐藏 ${esc(entry.hidden_quantity)}">
      <span class="queue-position">#${esc(entry.queue_position)}</span>
      <span class="chip-id">${esc(entry.order_id)}</span>
      <span class="chip-qty">${esc(entry.visible_quantity)}</span>
      ${iceberg ? `<span class="chip-hidden">藏${esc(entry.hidden_quantity)}</span>` : ""}
      ${cancel}
    </span>
  `;
}

function renderLevel(level, side) {
  return `
    <div class="level ${side === "bid" ? "bid" : "ask"}">
      <div class="level-head">
        <span class="level-price ${side === "bid" ? "buy-text" : "sell-text"}">${esc(level.price)}</span>
        <span class="level-visible">可见量 ${esc(level.visible_quantity)}</span>
      </div>
      <div class="queue">
        ${level.queue.map((entry, index) => queueChip({ ...entry, queue_position: index + 1 })).join("")}
      </div>
    </div>
  `;
}

function renderBook(book) {
  const asks = $("asks-levels");
  const bids = $("bids-levels");

  asks.innerHTML = book.asks.length
    ? book.asks.map((level) => renderLevel(level, "ask")).join("")
    : '<div class="no-levels">暂无卖盘</div>';

  bids.innerHTML = book.bids.length
    ? book.bids.map((level) => renderLevel(level, "bid")).join("")
    : '<div class="no-levels">暂无买盘</div>';

  const bestBid = currentState.stats.best_bid;
  const bestAsk = currentState.stats.best_ask;
  $("book-spread").textContent =
    bestBid != null && bestAsk != null
      ? `最优买 ${bestBid} · 最优卖 ${bestAsk} · 价差 ${integerSubtract(bestAsk, bestBid)}`
      : "盘口暂无双边报价";
}

function renderEvents(events) {
  const list = $("events-list");
  if (!events.length) {
    list.innerHTML = '<div class="empty-inline">暂无事件</div>';
    return;
  }

  list.innerHTML = events
    .map((event) => {
      const time = new Date(event.created_at * 1000).toLocaleTimeString("zh-CN", { hour12: false });
      return `
        <div class="event event-${esc(event.type)}">
          <div class="event-time">${esc(time)} · #${esc(event.sequence)}</div>
          <div class="event-message">${esc(event.message)}</div>
        </div>
      `;
    })
    .join("");
}

function renderScenarios() {
  const container = $("scenario-list");
  if (!scenarios.length) {
    container.innerHTML = '<div class="empty-inline">暂无样例</div>';
    return;
  }

  container.innerHTML = scenarios
    .map(
      (scenario) => `
      <article class="scenario" data-scenario="${esc(scenario.id)}">
        <h3>${esc(scenario.name)}</h3>
        <p>${esc(scenario.summary)}</p>
        <div class="btn-row">
          <button class="btn btn-scenario" data-play="${esc(scenario.id)}" type="button">▶ 分步播放</button>
          <button class="btn" data-run="${esc(scenario.id)}" type="button">⚡ 直接出结果</button>
        </div>
        <details>
          <summary>查看步骤与预期</summary>
          <ol>
            ${scenario.steps
              .map(
                (step, index) => `
                <li data-step-line="${index}">
                  <button type="button" class="step-fill" data-fill-scenario="${esc(scenario.id)}" data-fill-index="${index}">
                    ${index + 1}. ${esc(step.label)} ↺ 填入表单
                  </button>
                </li>`
              )
              .join("")}
          </ol>
          <div class="expect">
            <strong>核对点</strong>
            <ul>${scenario.expected.map((item) => `<li>${esc(item)}</li>`).join("")}</ul>
          </div>
        </details>
      </article>`
    )
    .join("");
}

function fillForm(payload) {
  $("side").value = payload.side || "buy";
  $("order-type").value = payload.order_type || "limit";
  $("price").value = payload.price ?? "";
  $("quantity").value = payload.quantity ?? "";
  $("display-quantity").value = payload.display_quantity ?? "";
  $("client-order-id").value = payload.client_order_id ?? "";
  syncOrderTypeUI();
  clearFormAlerts();
  showToast("样例步骤已填入表单，可手动提交", "success");
  $("order-form").scrollIntoView({ behavior: "smooth", block: "start" });
}

function syncOrderTypeUI() {
  const type = $("order-type").value;
  $("display-field").classList.toggle("hidden", type !== "iceberg");
  $("display-quantity").required = type === "iceberg";

  const hint = $("form-hint");
  if (type === "iceberg") {
    hint.textContent = "当前展示量耗尽后补一份，冰山单排到同价队尾；当前来单仍继续撮合。";
  } else if (type === "fok") {
    hint.textContent = "FOK 会检查限价内全部可成交量（含冰山隐藏余量）；不能整笔成交时，成交、余量和队列均不变。";
  } else {
    hint.textContent = "普通限价单未成交部分会按当前队列顺序入簿，不发生补量让位。";
  }
}

async function runScenarioDirect(scenarioId) {
  if (scenarioRunning) return;
  try {
    showToast("正在运行样例…");
    const result = await api(`/api/scenarios/${encodeURIComponent(scenarioId)}/run`, { method: "POST" });
    currentState = result.state;
    renderAll();
    showToast(`样例「${result.scenario.name}」已完成，可核对成交与队列`, "success");
  } catch (error) {
    showToast(error.message, "error");
  }
}

async function playScenario(scenarioId) {
  if (scenarioRunning) return;
  const scenario = scenarios.find((item) => item.id === scenarioId);
  if (!scenario) return;

  scenarioRunning = true;
  document.querySelectorAll("[data-play], [data-run]").forEach((button) => (button.disabled = true));

  try {
    await api("/api/reset", { method: "POST", body: JSON.stringify({}) });
    await refreshState();
    showToast(`开始播放：${scenario.name}`);

    for (let index = 0; index < scenario.steps.length; index += 1) {
      document
        .querySelectorAll(`[data-scenario="${CSS.escape(scenarioId)}"] [data-step-line]`)
        .forEach((line) => line.classList.remove("flash"));
      const line = document.querySelector(
        `[data-scenario="${CSS.escape(scenarioId)}"] [data-step-line="${index}"]`
      );
      line?.classList.add("flash");

      await api("/api/orders", {
        method: "POST",
        body: JSON.stringify(scenario.steps[index].payload),
      });
      await refreshState();
      await sleep(950);
    }

    showToast(`播放完成：${scenario.name}，请核对右侧队列与成交明细`, "success");
  } catch (error) {
    showToast(`播放中断：${error.message}`, "error");
  } finally {
    scenarioRunning = false;
    document.querySelectorAll("[data-play], [data-run]").forEach((button) => (button.disabled = false));
    document
      .querySelectorAll(`[data-scenario="${CSS.escape(scenarioId)}"] [data-step-line]`)
      .forEach((line) => line.classList.remove("flash"));
  }
}

async function cancelOrder(orderId, triggerButton) {
  if (triggerButton) triggerButton.disabled = true;
  try {
    const result = await api(`/api/orders/${encodeURIComponent(orderId)}/cancel`, { method: "POST" });
    currentState = result.state;
    renderAll();
    showToast(`订单 ${orderId} 已撤销`, "success");
  } catch (error) {
    showToast(error.message, "error");
    await refreshState().catch(() => {});
  }
}

function bindEvents() {
  $("order-type").addEventListener("change", syncOrderTypeUI);

  $("order-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    clearFormAlerts();

    const orderType = $("order-type").value;

    $("submit-btn").disabled = true;
    try {
      // Build the payload inside try/catch so BigInt/positive-integer
      // validation failures surface as in-form errors instead of unhandled
      // rejections.
      const payload = {
        side: $("side").value,
        order_type: orderType,
        price: readPositiveInteger($("price"), "价格"),
        quantity: readPositiveInteger($("quantity"), "数量"),
      };

      if (orderType === "iceberg") {
        payload.display_quantity = readPositiveInteger($("display-quantity"), "单次展示量");
        if (BigInt(payload.display_quantity) > BigInt(payload.quantity)) {
          throw new Error("单次展示量不能大于订单总数量");
        }
      }

      const clientOrderId = $("client-order-id").value.trim();
      if (clientOrderId) payload.client_order_id = clientOrderId;

      const result = await api("/api/orders", { method: "POST", body: JSON.stringify(payload) });
      currentState = result.state;
      renderAll();

      if (result.fok_cancelled) {
        showFormAlert("form-error", "FOK 无法在限价内整笔成交，已整单撤销；成交明细、挂单余量和排队顺序保持不变。");
        showToast("FOK 已撤销，盘口未变", "error");
      } else if (result.filled) {
        showFormAlert("form-success", "订单已全部成交。");
        showToast("订单已全部成交", "success");
      } else {
        showFormAlert("form-success", "订单已撮合，未成交部分已按规则入簿。");
        showToast("部分/暂无成交，余量已入簿", "success");
      }
    } catch (error) {
      showFormAlert("form-error", error.message);
      showToast(error.message, "error");
    } finally {
      $("submit-btn").disabled = false;
    }
  });

  $("refresh-btn").addEventListener("click", async () => {
    try {
      await refreshState();
      showToast("状态已刷新", "success");
    } catch (error) {
      showToast(error.message, "error");
    }
  });

  $("refresh-book").addEventListener("click", () => refreshState().catch((error) => showToast(error.message, "error")));

  $("reset-btn").addEventListener("click", async () => {
    try {
      await api("/api/reset", { method: "POST", body: JSON.stringify({}) });
      await refreshState();
      clearFormAlerts();
      showToast("撮合引擎已清空", "success");
    } catch (error) {
      showToast(error.message, "error");
    }
  });

  $("scenario-list").addEventListener("click", async (event) => {
    const playButton = event.target.closest("[data-play]");
    if (playButton) {
      await playScenario(playButton.dataset.play);
      return;
    }

    const runButton = event.target.closest("[data-run]");
    if (runButton) {
      await runScenarioDirect(runButton.dataset.run);
      return;
    }

    const fillButton = event.target.closest("[data-fill-scenario]");
    if (fillButton) {
      const scenario = scenarios.find((item) => item.id === fillButton.dataset.fillScenario);
      const step = scenario?.steps?.[Number(fillButton.dataset.fillIndex)];
      if (step) fillForm(step.payload);
    }
  });

  document.addEventListener("click", (event) => {
    const cancelButton = event.target.closest("[data-cancel-order]");
    if (cancelButton) cancelOrder(cancelButton.dataset.cancelOrder, cancelButton);
  });
}

async function init() {
  bindEvents();
  syncOrderTypeUI();

  try {
    const [health, scenarioData] = await Promise.all([
      api("/healthz"),
      api("/api/scenarios"),
    ]);
    scenarios = scenarioData.scenarios;
    renderScenarios();
    $("health-pill").textContent = health.ok ? "服务正常" : "服务异常";
    $("health-pill").className = "pill pill-ok";
  } catch (error) {
    $("health-pill").textContent = "服务不可用";
    $("health-pill").className = "pill pill-bad";
    showToast(error.message, "error");
  }

  try {
    await refreshState();
  } catch (error) {
    showToast(`状态加载失败：${error.message}`, "error");
  }
}

init();
