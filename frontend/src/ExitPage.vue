<script setup>
import { apiUrl } from './api.js'
// 进场门槛：跨所双永续（Hyperliquid 每小时结算 vs okx/gate/bitget 每 8 小时结算）。
// 把"开仓门槛"从低往高扫一遍：低了天天进出，亏的是摩擦；高了一个月都碰不到。不是收益预测。
import { ref, computed, onMounted, watch } from 'vue'

const notional = ref(10000)
const feeHl = ref(0.045)
const feeOther = ref(0.05)
const slip = ref(0.02)
const data = ref(null)
const err = ref('')
const loading = ref(false)
const sel = ref('ALL')                 // ALL = 六组合计，或 'BTC|okx' 这样的单组

const NOTIONALS = [1000, 10000, 50000, 100000]
const usd = (v) => (v === null || v === undefined ? '—' : (v >= 0 ? '+' : '−') + Math.abs(v).toLocaleString('en-US', { maximumFractionDigits: 0 }))
const usd0 = (v) => (v === null || v === undefined ? '—' : '$' + v.toLocaleString('en-US', { maximumFractionDigits: 0 }))
const pct0 = (v) => (v * 100).toFixed(0) + '%'
const pct2 = (v) => (v * 100).toFixed(2) + '%'

let timer = null
async function load() {
  loading.value = true; err.value = ''
  try {
    const q = `?notional=${notional.value}&fee_hl=${feeHl.value}&fee_other=${feeOther.value}&slip=${slip.value}`
    const d = await fetch(apiUrl('/api/exit_sweep') + q).then((x) => x.json())
    if (!d.ok) { data.value = null; err.value = d.error } else { data.value = d }
  } catch (e) {
    err.value = '连不上后端，请确认 “crypto-arb Backend” 窗口还在运行；线上访问请稍后刷新重试'
  } finally { loading.value = false }
}
onMounted(load)
watch([notional, feeHl, feeOther, slip], () => { clearTimeout(timer); timer = setTimeout(load, 350) })   // 拖动滑块时不要每动一下就请求

// 当前选择的数据：合计 or 单组
const rows = computed(() => {
  if (!data.value) return []
  const th = data.value.params.thresholds
  if (sel.value === 'ALL') return data.value.total.map((t) => ({ th: t.th, n: t.n_trades, net: t.net }))
  const g = data.value.groups.find((x) => `${x.coin}|${x.ex}` === sel.value)
  return g ? g.sweep.map((t) => ({ th: t.th, n: t.n_trades, net: t.net })) : th.map((t) => ({ th: t, n: 0, net: 0 }))
})
const holdNet = computed(() => {
  if (!data.value) return null
  if (sel.value === 'ALL') return data.value.hold_total
  const g = data.value.groups.find((x) => `${x.coin}|${x.ex}` === sel.value)
  return g && g.hold ? g.hold.net : null
})
const statsNow = computed(() => {
  if (!data.value) return null
  const gs = sel.value === 'ALL' ? data.value.groups : data.value.groups.filter((x) => `${x.coin}|${x.ex}` === sel.value)
  if (!gs.length) return null
  return { mean: gs.reduce((a, g) => a + g.stats.mean, 0) / gs.length, max: Math.max(...gs.map((g) => g.stats.max)), min: Math.min(...gs.map((g) => g.stats.min)),
           ge15: gs.reduce((a, g) => a + g.stats.ge15_ratio, 0) / gs.length, hours: gs[0].hours }
})
const maxThHit = computed(() => (data.value ? Math.max(...data.value.groups.map((g) => Math.max(g.stats.max, -g.stats.min))) : 0))

// 柱状图：每个门槛一根柱子，高度 = 净收益；上方标笔数
const W = 560, H = 236, PAD = 36
const bars = computed(() => {
  const r = rows.value
  if (!r.length) return { items: [], zeroY: H / 2, lo: 0, hi: 0 }
  const lo = Math.min(...r.map((x) => x.net), 0), hi = Math.max(...r.map((x) => x.net), 0)
  const y = (v) => PAD / 2 + ((hi - v) / (hi - lo || 1)) * (H - PAD * 2.4)   // 底部多留约 1 个 PAD，给长柱的数字和横轴标签各留一行
  const bw = (W - PAD * 2) / r.length
  return { zeroY: y(0), lo, hi, items: r.map((x, i) => ({ i, x: PAD + i * bw + bw * 0.18, w: bw * 0.64, y: Math.min(y(x.net), y(0)), h: Math.max(Math.abs(y(x.net) - y(0)), x.n ? 1.5 : 0),
    neg: x.net < 0, none: x.n === 0, cx: PAD + i * bw + bw / 2, th: x.th, n: x.n, net: x.net })) }
})

const paybackRows = computed(() => (data.value ? data.value.payback.rows : []))
const reachable = (apr) => (data.value ? apr <= maxThHit.value : false)
</script>

<template>
  <div class="ex">
    <div class="head">
      <div>
        <h1 class="serif">进场门槛：<br />价差要大到什么程度，才值得做？</h1>
        <div class="sub">
          <b>跨所双永续</b>：在 Hyperliquid 和另一家交易所，对同一个币<b>一边做多、一边做空</b>，价格涨跌互相抵消，赚的是<b>两边资金费率之差</b>。
          Hyperliquid 每小时结算，okx / gate / bitget 每 8 小时结算。每次进出要付一笔固定摩擦，所以<b>价差太小，进出一次就亏</b>。
          这页把“开仓门槛”从 5% 扫到 120%，用过去 30 天的真实费率回放，看哪一档才有得赚。这是机制演示，<b>不是收益预测</b>。
        </div>
      </div>
      <div class="honest">⚠ 只回放了 BTC、ETH 和过去 30 天，这个月两个币的费率都很平淡。<b>极端行情（费率暴涨暴跌）这里没覆盖</b>，不要用它推断山寨币。</div>
    </div>

    <div v-if="err" class="err">{{ err }}</div>
    <div v-if="loading && !data" class="err">正在计算……</div>

    <div class="box">
      <div class="row">
        <span class="lbl">本金（每条腿）</span>
        <span v-for="n in NOTIONALS" :key="n" class="chip" :class="{ on: notional === n }" @click="notional = n">{{ usd0(n) }}</span>
      </div>
      <div class="row" style="margin-top: 10px">
        <span class="lbl">Hyperliquid 吃单费 {{ feeHl.toFixed(3) }}%</span><input type="range" min="0" max="0.1" step="0.005" v-model.number="feeHl" />
        <span class="lbl" style="margin-left: 14px">对手所吃单费 {{ feeOther.toFixed(3) }}%</span><input type="range" min="0" max="0.1" step="0.005" v-model.number="feeOther" />
        <span class="lbl" style="margin-left: 14px">滑点 {{ slip.toFixed(3) }}%/次</span><input type="range" min="0" max="0.1" step="0.005" v-model.number="slip" />
      </div>
      <div v-if="data" class="note2">
        来回一次（开仓 + 平仓，两条腿共 4 笔成交）固定摩擦 <b>{{ usd0(data.payback.friction) }}</b>，占本金 <b>{{ pct2(data.payback.friction_pct) }}</b>。
        手续费用的是公开档位，<b>没有逐家核对</b>，请按自己的账户改。
      </div>
    </div>

    <template v-if="data">
      <div class="cards">
        <div class="card"><div class="k">价差平均（小时年化）</div><div class="v">{{ statsNow ? pct2(statsNow.mean) : '—' }}</div><div class="s">Hyperliquid 减对手所，正 = 做空 HL 有利</div></div>
        <div class="card"><div class="k">最大价差</div><div class="v">{{ statsNow ? pct0(statsNow.max) : '—' }}</div><div class="s">反方向最大 {{ statsNow ? pct0(-statsNow.min) : '—' }}</div></div>
        <div class="card"><div class="k">价差 ≥15% 的小时</div><div class="v">{{ statsNow ? pct0(statsNow.ge15) : '—' }}</div><div class="s">共 {{ statsNow ? statsNow.hours : '—' }} 小时</div></div>
        <div class="card"><div class="k">拿满整月不动（对照）</div><div class="v" :class="holdNet < 0 ? 'neg' : 'pos'">{{ usd(holdNet) }}</div><div class="s">只付一次摩擦</div></div>
      </div>

      <div class="box">
        <div class="row">
          <span class="lbl">看哪一组</span>
          <span class="chip" :class="{ on: sel === 'ALL' }" @click="sel = 'ALL'">六组合计</span>
          <span v-for="g in data.groups" :key="g.coin + g.ex" class="chip" :class="{ on: sel === g.coin + '|' + g.ex }" @click="sel = g.coin + '|' + g.ex">{{ g.coin }} × {{ g.ex }}</span>
        </div>
      </div>

      <div class="layout">
        <div class="box">
          <div class="pt">开仓门槛 → 过去 30 天回放净收益（柱），上方数字 = 交易笔数</div>
          <svg :viewBox="`0 0 ${W} ${H}`" class="chart">
            <line :x1="PAD" :x2="W - PAD" :y1="bars.zeroY" :y2="bars.zeroY" stroke="#d9d0bd" stroke-dasharray="2 3" />
            <g v-for="b in bars.items" :key="b.i">
              <rect :x="b.x" :width="b.w" :y="b.y" :height="b.h" :fill="b.none ? '#d9d0bd' : (b.neg ? '#b4402f' : '#1d6a4f')" rx="2" />
              <text :x="b.cx" :y="H - 16" font-size="10.5" text-anchor="middle" fill="#4c6354">{{ pct0(b.th) }}</text>
              <text :x="b.cx" :y="b.neg ? b.y + b.h + 11 : b.y - 4" font-size="10" text-anchor="middle" :fill="b.none ? '#9aa89f' : (b.neg ? '#b4402f' : '#1d6a4f')">{{ b.none ? '无' : usd(b.net) }}</text>
              <text :x="b.cx" :y="H - 4" font-size="9.5" text-anchor="middle" fill="#6b7d70">{{ b.n }} 笔</text>
            </g>
          </svg>
          <div class="note2">
            <b>灰柱 = 这个月一次都没碰到</b>。门槛 30% 以上，六组里没有任何一小时价差达到（最大也只有 {{ pct0(maxThHit) }}）。
            门槛越低进场越频繁，每次都付一遍摩擦，所以<b>越低亏得越多</b>。
          </div>
        </div>

        <div class="box">
          <div class="pt">价差年化 → 要拿几天才赚回一次摩擦</div>
          <div v-for="r in paybackRows" :key="r.apr" class="brow">
            <div class="bn">价差 {{ pct0(r.apr) }}</div>
            <div class="bt"><div class="bb" :style="{ width: Math.min(100, r.days * 3) + '%', background: reachable(r.apr) ? '#1d6a4f' : '#b8c2ba' }"></div></div>
            <div class="bv">{{ r.days }} 天</div>
          </div>
          <div class="note2">
            纯公式：<b>每天赚 = 本金 × 价差 ÷ 365</b>，回本天数 = 摩擦 ÷ 每天赚。绿色 = 这个月真的出现过这么大的价差，灰色 = 没出现过。
            价差只有个位数年化时，要<b>拿十几天甚至一个月</b>才回本，而我们的价差平均只有几个点。
          </div>
        </div>
      </div>

      <div class="box">
        <div class="pt">这页想让你自己看出来的三件事</div>
        <ul class="cav">
          <li><b>亏的是摩擦，不是方向</b>：把滑块的三项费率都拖到 0，所有柱子都会变正。费率一高，进出越频繁亏越多。</li>
          <li><b>这页只扫了“开仓门槛”</b>：平仓规则（止损、转负平仓、衰减平仓、最长持有）固定用默认值，<b>没有单独验证它们有没有用</b>。整月回放里带着这些规则也是亏的；而这个月的价差平均只有几个点年化，远低于回本所需，这个解释和数据吻合，但规则本身有没有帮助，这页没有验证。</li>
          <li><b>门槛要高到这个月一笔都开不了</b>：VOOI 的开源范例把默认开仓门槛设在 70% 年化；我们的 BTC、ETH 这个月最大价差只有 {{ pct0(maxThHit) }}，在这个门槛下<b>一次仓都开不了</b>。是不是在别的币或别的行情里能碰到，这页没有数据，不能下结论。</li>
        </ul>
      </div>

      <div class="box">
        <div class="pt">读这个页面要记住的几件事（数据更新于 {{ data.updated }}）</div>
        <ul class="cav"><li v-for="c in data.caveats" :key="c">{{ c }}</li></ul>
      </div>
    </template>
  </div>
</template>

<style scoped>
.ex { --paper: #f8f4eb; --ink: #14301f; --ink2: #4c6354; --line: #d9d0bd; --green: #1d6a4f; --lime: #b7e35a; --amber: #c9791f; --red: #b4402f; color: var(--ink); font-size: 14px; line-height: 1.5; padding: 8px 0 30px; }
.serif { font-family: 'Noto Serif SC', 'Songti SC', Georgia, serif; }
.head { display: flex; justify-content: space-between; gap: 30px; align-items: flex-end; margin-bottom: 14px; }
h1 { font-size: 30px; line-height: 1.15; margin: 0 0 6px; }
.sub { color: var(--ink2); max-width: 680px; }
.honest { border-left: 3px solid var(--amber); padding: 4px 12px; font-size: 12px; color: var(--ink2); max-width: 340px; background: #fff8ea; }
.err { background: #fff8ea; border: 1px solid #ecd9a8; color: #7a5a14; padding: 10px 14px; border-radius: 10px; margin: 10px 0; }
.box { background: var(--paper); border: 1px solid var(--line); border-radius: 14px; padding: 12px 16px; margin-bottom: 14px; }
.row { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
.lbl { font-size: 12px; color: var(--ink2); }
.chip { border: 1px solid var(--line); background: var(--paper); padding: 5px 13px; border-radius: 999px; cursor: pointer; font-size: 13px; color: var(--ink2); user-select: none; }
.chip.on { background: var(--lime); border-color: #8fbf2f; color: #14301f; font-weight: 600; }
input[type=range] { accent-color: #1d6a4f; width: 110px; }
.cards { display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; margin-bottom: 14px; }
.card { background: var(--paper); border: 1px solid var(--line); border-radius: 12px; padding: 12px 14px; }
.card .k { font-size: 12px; color: var(--ink2); } .card .v { font-size: 24px; font-weight: 700; margin-top: 2px; } .card .s { font-size: 12px; color: var(--ink2); }
.neg { color: var(--red); } .pos { color: var(--green); }
.layout { display: grid; grid-template-columns: 1.1fr 1fr; gap: 14px; }
.pt { font-weight: 700; font-size: 13px; margin-bottom: 6px; }
.chart { width: 100%; height: auto; }
.brow { display: grid; grid-template-columns: 90px 1fr 60px; gap: 8px; align-items: center; padding: 4px 0; font-size: 12.5px; border-bottom: 1px dashed var(--line); }
.bt { height: 12px; background: #efe8d8; border-radius: 3px; overflow: hidden; }
.bb { height: 100%; border-radius: 3px; } .bv { text-align: right; font-variant-numeric: tabular-nums; }
.note2 { font-size: 12px; color: var(--ink2); margin-top: 8px; }
.cav { margin: 0; padding-left: 18px; font-size: 12.5px; color: var(--ink2); }
.cav li { margin-bottom: 4px; }
@media (max-width: 1000px) { .layout { grid-template-columns: 1fr; } .cards { grid-template-columns: repeat(2, 1fr); } .head { flex-direction: column; align-items: flex-start; } }
</style>
