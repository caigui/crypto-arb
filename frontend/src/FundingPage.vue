<script setup>
import { apiUrl, poll } from './api.js'
import { ref, computed, onMounted, onBeforeUnmount, h } from 'vue'
import {
  NCard, NDataTable, NGrid, NGi, NStatistic, NTag, NSpace, NAlert, NText,
  NSwitch, NSelect, NTooltip, NInput, NInputNumber,
} from 'naive-ui'
import { use } from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'
import { LineChart } from 'echarts/charts'
import { GridComponent, TooltipComponent, LegendComponent } from 'echarts/components'
import VChart from 'vue-echarts'

use([CanvasRenderer, LineChart, GridComponent, TooltipComponent, LegendComponent])

const data = ref(null)
const history = ref([])
const selected = ref('BTC')
const error = ref('')
const onlyPositive = ref(false)
const minVenues = ref(1)
const showUnknown = ref(true)
const keyword = ref('')

// ---- 可调参数：改了以后，净年化和回本天数立刻按新参数重算（公式与后端一致）----
const holdDays = ref(30)        // 假设持有多少天，用来摊销开平仓成本
const feeSpot = ref(null)       // 现货手续费覆盖值（%）；留空 = 用各交易所自己的费率
const feePerp = ref(null)       // 永续手续费覆盖值（%）；留空 = 用各交易所自己的费率
const fillMode = ref('perp_maker')   // 成交方式，默认"先挂永续，再吃现货"
const FILL = {
  taker:      { spot: 'taker', perp: 'taker' },
  perp_maker: { spot: 'taker', perp: 'maker' },
  spot_maker: { spot: 'maker', perp: 'taker' },
  maker:      { spot: 'maker', perp: 'maker' },
}
const fillOptions = [
  { label: '全吃单（最保守）', value: 'taker' },
  { label: '先挂永续，再吃现货', value: 'perp_maker' },
  { label: '先挂现货，再吃永续', value: 'spot_maker' },
  { label: '全挂单（最省，可能不成交）', value: 'maker' },
]
const feeTable = computed(() => (data.value && data.value.params.fees) || {})
const FALLBACK = { spot_pct: 0.10, perp_pct: 0.05, spot_maker_pct: null, perp_maker_pct: null, verified: false }
const feesOf = (ex) => (data.value && data.value.params.fees && data.value.params.fees[ex]) || FALLBACK
// 某一条腿实际用的费率（%）。选了挂单但该所没有核对过挂单费率，就退回吃单
const legPct = (ex, leg) => {
  const f = feesOf(ex)
  const wantMaker = FILL[fillMode.value][leg] === 'maker'
  const maker = leg === 'spot' ? f.spot_maker_pct : f.perp_maker_pct
  const taker = leg === 'spot' ? f.spot_pct : f.perp_pct
  return wantMaker && maker !== null && maker !== undefined ? maker : taker
}
const fellBack = (ex) => {
  const f = feesOf(ex)
  return (FILL[fillMode.value].spot === 'maker' && (f.spot_maker_pct === null || f.spot_maker_pct === undefined)) ||
         (FILL[fillMode.value].perp === 'maker' && (f.perp_maker_pct === null || f.perp_maker_pct === undefined))
}
const spotPctOf = (b) => (feeSpot.value !== null && feeSpot.value !== undefined ? feeSpot.value : legPct(b.carry_ex, 'spot'))
const perpPctOf = (b) => (feePerp.value !== null && feePerp.value !== undefined ? feePerp.value : legPct(b.carry_ex, 'perp'))
// 开平仓成本（小数）= 现货买卖各一次 + 永续开平各一次
const costOf = (b) => (2 * spotPctOf(b) + 2 * perpPctOf(b)) / 100
const annualOf = (b) => (costOf(b) / Math.max(holdDays.value, 0.01)) * 365
const netOf = (b) => (b.carry_apr === null || b.carry_apr === undefined ? null : Math.abs(b.carry_apr) - annualOf(b))
const breakevenOf = (b) => {
  if (b.carry_apr === null || b.carry_apr === undefined) return null
  const daily = Math.abs(b.carry_apr) / 365
  return daily <= 1e-9 ? null : costOf(b) / daily
}
const onlyMajor = ref(true)       // 默认只看主流币，避免一打开就是几百个小币
const onlyDoable = ref(false)     // 只看"能做期现"的
const hlMinVlm = ref(1_000_000)   // Hyperliquid 日成交额门槛（美元）。只作用于"有 HL 数据"的币；0 = 不过滤
const VLM_OPTIONS = [
  { label: 'HL 不限成交额', value: 0 },
  { label: 'HL 日成交额 ≥ 10 万', value: 100_000 },
  { label: 'HL 日成交额 ≥ 100 万', value: 1_000_000 },
  { label: 'HL 日成交额 ≥ 1000 万', value: 10_000_000 },
]
const usdShort = (v) => (v === null || v === undefined ? '—' : v >= 1e8 ? (v / 1e8).toFixed(1) + ' 亿' : v >= 1e4 ? (v / 1e4).toFixed(0) + ' 万' : Math.round(v).toString())

// 主流币清单（可按需增减）。搜索框有输入时，会忽略这个开关，直接在全部币里搜。
const MAJORS = new Set([
  'BTC', 'ETH', 'BNB', 'SOL', 'XRP', 'DOGE', 'ADA', 'TRX', 'LINK', 'AVAX', 'DOT', 'LTC',
  'BCH', 'ATOM', 'UNI', 'NEAR', 'APT', 'ARB', 'OP', 'SUI', 'AAVE', 'FIL', 'ETC', 'HYPE', 'TON', 'ENA',
])

// 期现行是否"可信"：费率年化没有超过 200%，且至少有两家 CEX 能互相印证。不可信的行仍然显示，但排到后面，也不参与"当前净年化最高"
const carryTrusted = (b) => !b.carry_abnormal && !b.single_source
const hlThin = (b) => hlMinVlm.value > 0 && b.hl_vlm_usd !== null && b.hl_vlm_usd !== undefined && b.hl_vlm_usd < hlMinVlm.value
const ageText = (sec) => (sec && sec > 0 ? ` · ${Math.max(1, Math.round(sec / 60))}分前` : '')
const apr = (v, d = 2) => (v === null || v === undefined ? '-' : (v * 100).toFixed(d) + '%')
const sign = (v) => (v === null || v === undefined ? '' : v > 0 ? 'success' : v < 0 ? 'error' : 'default')

async function load() {
  try {
    const q = `?min_venues=${minVenues.value}&only_positive=${onlyPositive.value}`
    const [d, hs] = await Promise.all([
      fetch(apiUrl('/api/funding') + q).then((x) => x.json()),
      fetch(apiUrl('/api/funding_history?base=') + encodeURIComponent(selected.value)).then((x) => x.json()),
    ])
    data.value = d
    history.value = hs
    error.value = ''
  } catch (e) {
    error.value = '连不上后端，请确认 “crypto-arb Backend” 窗口还在运行'
  }
}

let stopPoll
onMounted(() => { stopPoll = poll(load, { dev: 10000, prod: 60000 }) })
onBeforeUnmount(() => stopPoll && stopPoll())

const exchanges = computed(() => (data.value ? data.value.params.exchanges : []))
const rows = computed(() => {
  if (!data.value) return []
  let list = data.value.board
  const kw = keyword.value.trim().toUpperCase()
  if (kw) {
    list = list.filter((b) => b.base.toUpperCase().includes(kw))     // 有搜索词：在全部币里搜
  } else if (onlyMajor.value) {
    list = list.filter((b) => MAJORS.has(b.base))
  }
  if (onlyDoable.value) list = list.filter((b) => b.carry_apr !== null && b.carry_apr !== undefined)
  if (!showUnknown.value) list = list.filter((b) => !b.any_unknown_interval)
  // 排序：① 能做期现且可信（按重算后的净年化）→ ② 能做期现但不可信（费率异常或只有一家）→ ③ 不能做期现（按排除默认值/异常值后的跨所年化差）
  const tier = (b) => (netOf(b) === null ? 2 : carryTrusted(b) ? 0 : 1)
  return [...list].sort((a, b) => {
    const ta = tier(a), tb = tier(b)
    if (ta !== tb) return ta - tb
    if (ta < 2) return netOf(b) - netOf(a)
    return (b.spread_real ?? -Infinity) - (a.spread_real ?? -Infinity)
  })
})

const columns = computed(() => {
  const exCols = exchanges.value.map((ex) => ({
    title: ex + ' 年化',
    key: 'ex_' + ex,
    width: ex === 'hyperliquid' ? 150 : 110,
    render: (r) => {
      const v = r.venues[ex]
      if (!v) return '-'
      const text = apr(v.apr)
      const unknown = !v.interval_known
      const isHl = ex === 'hyperliquid'
      const thin = isHl && hlThin(r)
      return h(
        NTooltip,
        {},
        {
          trigger: () =>
            h('span', {
              style: Object.assign(
                v.is_default
                  ? { color: '#8a8f87', textDecoration: 'line-through' }
                  : { color: v.apr > 0 ? '#1d6a4f' : v.apr < 0 ? '#b4402f' : '#6b7d70' },
                v.age_sec > 0 || thin ? { opacity: 0.55, fontStyle: 'italic' } : {},
                { whiteSpace: 'nowrap' },
              ),
            }, text + (v.is_default ? ' 默认' : '') + (unknown ? ' ⚠' : '') + (thin ? ' 薄' : '') + ageText(v.age_sec)),
          default: () =>
            `单次费率 ${(v.rate * 100).toFixed(5)}% ｜ 结算周期 ${v.interval_h}h` +
            (v.is_default ? ' ｜ 这是交易所的默认基准费率（几轮采样不变），不是真实的多空供需，不计入机会' : '') +
            (v.age_sec > 0 ? ` ｜ 这家交易所本轮取数失败，显示的是 ${Math.round(v.age_sec / 60)} 分钟前的数据` : '') +
            (unknown ? '（该所未返回周期，按 8h 估算）' : '') +
            (isHl ? ` ｜ Hyperliquid：每小时结算；24h 成交额 ${usdShort(v.vlm_usd)} 美元，持仓量 ${usdShort(v.oi_usd)} 美元` +
              (thin ? '；成交额低于你设的门槛，盘口可能很薄，看到的价差未必吃得进去' : '') + '；链上永续，没有现货腿' : ''),
        },
      )
    },
  }))
  return [
    { title: '币种', key: 'base', width: 90, fixed: 'left' },
    ...exCols,
    {
      title: '跨所年化差',
      key: 'spread_apr',
      width: 110,
      render: (r) => h(NTooltip, {}, {
        trigger: () => h('span', { style: { cursor: 'help', color: r.spread_real === null || r.spread_real === undefined ? '#8a8f87' : undefined } },
          r.spread_real === null || r.spread_real === undefined ? '—' : apr(r.spread_real)),
        default: () => `排除默认基准费率后，最高所减最低所。` +
          (r.spread_real === null || r.spread_real === undefined ? '真实费率不足两家（其余是默认值），没有可比的价差。' : '') +
          (r.spread_apr !== null && r.spread_apr !== undefined ? ` 未排除默认值的原始差：${apr(r.spread_apr)}（含固定利息，容易虚高）。` : ''),
      }),
    },
    { title: 'HL 日成交额', key: 'hl_vlm_usd', width: 110, render: (r) => (r.hl_vlm_usd === null || r.hl_vlm_usd === undefined ? '—' : usdShort(r.hl_vlm_usd)) },
    {
      title: '期现净年化',
      key: 'net_apr',
      width: 130,
      render: (r) => {
        const net = netOf(r)
        if (net === null) {
          return h(NTooltip, {}, {
            trigger: () => h('span', { style: { color: '#6b7d70', cursor: 'help' } }, '不可做期现'),
            default: () => r.carry_reason || '-',
          })
        }
        return h(NTag, { type: net > 0 ? 'success' : 'error', bordered: false }, { default: () => apr(net) })
      },
    },
    {
      title: '回本天数',
      key: 'breakeven_days',
      width: 90,
      render: (r) => { const d = breakevenOf(r); return d === null ? '-' : d.toFixed(1) },
    },
    {
      title: '提示',
      key: 'flags',
      width: 240,
      render: (r) => {
        const tags = []
        if (r.carry_age_sec > 0) tags.push(h(NTag, { size: 'small', type: 'warning', bordered: false }, { default: () => `期现数据${Math.max(1, Math.round(r.carry_age_sec / 60))}分钟前` }))
        if (r.single_venue) tags.push(h(NTag, { size: 'small', type: 'warning', bordered: false }, { default: () => '仅一所有此合约' }))
        else if (r.single_source && netOf(r) !== null) tags.push(h(NTooltip, {}, { trigger: () => h(NTag, { size: 'small', type: 'warning', bordered: false }, { default: () => '单一来源' }), default: () => '做期现的那一家以外，没有第二家 CEX 给出"非默认、同为正"的真实费率来印证（其余家要么没这个合约，要么是默认值，要么是负的；Hyperliquid 是链上永续，不算印证）。不计入"当前净年化最高"，排在可信行后面。' }))
        if (r.carry_abnormal) tags.push(h(NTooltip, {}, { trigger: () => h(NTag, { size: 'small', type: 'error', bordered: false }, { default: () => '异常' }), default: () => '做期现的费率年化超过 200%，多半是小币每小时结算的瞬时极端读数或特殊合约，不可持续。不计入"当前净年化最高"，排在可信行后面。' }))
        if (r.zero_others) tags.push(h(NTag, { size: 'small', type: 'warning', bordered: false }, { default: () => '其余所费率为 0' }))
        return h(NSpace, { size: 4 }, { default: () => tags })
      },
    },
    { title: '做期现的所', key: 'carry_ex', width: 100, render: (r) => r.carry_ex || '-' },
  ]
})

const rowProps = (r) => ({
  style: 'cursor: pointer',
  onClick: () => {
    selected.value = r.base
    load()
  },
})

const fmt = (v) => (typeof v === 'number' ? v.toFixed(2) + '%' : v)
const chartOption = computed(() => ({
  tooltip: { trigger: 'axis', valueFormatter: fmt },
  legend: { data: exchanges.value, textStyle: { color: '#4c6354' } },
  grid: { left: 60, right: 20, top: 40, bottom: 30 },
  xAxis: { type: 'category', data: history.value.map((p) => p.t) },
  yAxis: { type: 'value', axisLabel: { formatter: (v) => v.toFixed(1) + '%' } },
  series: exchanges.value.map((ex) => ({
    name: ex, type: 'line', showSymbol: false, connectNulls: true,
    data: history.value.map((p) => (p[ex] === undefined ? null : p[ex] * 100)),
  })),
}))

const stat = computed(() => {
  if (!data.value) return { n: '-', pos: '-', best: '-' }
  const b = data.value.board
  const withNet = b.filter((x) => netOf(x) !== null)
  const trusted = withNet.filter(carryTrusted)
  const pos = trusted.filter((x) => netOf(x) > 0)
  const best = [...trusted].sort((a, c) => netOf(c) - netOf(a))[0]
  const doubtful = withNet.length - trusted.length
  return {
    n: b.length,
    pos: pos.length + ' / ' + trusted.length + '（另有 ' + doubtful + ' 个可疑，不计入）',
    best: best ? best.base + ' ' + apr(netOf(best)) : '-',
  }
})
</script>

<template>
  <div>
    <n-alert v-if="error" type="error" style="margin-bottom: 16px">{{ error }}</n-alert>

    <n-alert type="warning" style="margin-bottom: 12px" :show-icon="false">
      年化 = 单次费率 × (24 ÷ 结算周期) × 365，周期逐币取自交易所返回值。
      <b>期现净年化</b> = 费率年化 − 开平仓成本摊销。当前参数：持有 {{ holdDays }} 天，开平仓成本按<b>该币做期现的交易所</b>的真实费率算
      <template v-if="feeSpot !== null || feePerp !== null">（你已手动覆盖：现货 {{ feeSpot ?? '各所' }}% / 永续 {{ feePerp ?? '各所' }}%）</template>
      <template v-else>：
        <span v-for="(f, ex) in feeTable" :key="ex" style="margin-right: 10px">
          {{ ex }} 现货 {{ legPct(ex, 'spot') }}% + 永续 {{ legPct(ex, 'perp') }}%（成本 {{ (2 * (legPct(ex, 'spot') + legPct(ex, 'perp'))).toFixed(2) }}%）{{ f.verified ? '' : '⚠未核对' }}{{ fellBack(ex) ? '（缺挂单费率，已按吃单）' : '' }}
        </span>
      </template>。
      这是<b>此刻一次采样</b>的费率，不代表能持续；高年化往往对应小币、低流动性和高爆仓风险。
    </n-alert>

    <n-card size="small" style="margin-bottom: 12px">
      <n-space align="center" :size="16">
        <n-text strong>我的参数</n-text>
        <n-space align="center" :size="6">
          <n-text depth="3">持有天数</n-text>
          <n-input-number v-model:value="holdDays" :min="1" :max="365" size="small" style="width: 100px" />
        </n-space>
        <n-space align="center" :size="6">
          <n-text depth="3">成交方式</n-text>
          <n-select v-model:value="fillMode" :options="fillOptions" size="small" style="width: 190px" />
        </n-space>
        <n-space align="center" :size="6">
          <n-text depth="3">现货手续费 %</n-text>
          <n-input-number v-model:value="feeSpot" :min="0" :max="1" :step="0.01" size="small" style="width: 110px" placeholder="按各所" clearable />
        </n-space>
        <n-space align="center" :size="6">
          <n-text depth="3">永续手续费 %</n-text>
          <n-input-number v-model:value="feePerp" :min="0" :max="1" :step="0.01" size="small" style="width: 110px" placeholder="按各所" clearable />
        </n-space>
        <n-text depth="3" style="font-size: 12px">
          留空 = 用各交易所自己的费率（okx 取自你账户截图；gate / bitget 暂用普通档位，标⚠未核对）。填了就对所有币统一覆盖。
        </n-text>
      </n-space>
    </n-card>

    <n-space v-if="data" style="margin-bottom: 12px">
      <n-tag v-for="(st, ex) in data.per_ex" :key="ex"
             :type="st.ok ? 'success' : (st.initializing || st.stale_sec ? 'warning' : 'error')">
        <template v-if="st.ok">{{ ex }} 在线 {{ st.n }} 个币 · {{ st.secs }}s{{ st.tries > 1 ? ' · 重试' + (st.tries - 1) + '次' : '' }}</template>
        <template v-else-if="st.initializing">{{ ex }} 初始化未成功，后台会自动重试，成功后自动加入</template>
        <template v-else-if="st.stale_sec">{{ ex }} 本轮取数失败（{{ st.error }}，已试 {{ st.tries }} 次）· 沿用 {{ Math.round(st.stale_sec / 60) }} 分钟前的数据</template>
        <template v-else>{{ ex }} 失败（{{ st.error }}，已试 {{ st.tries || '-' }} 次）· 没有可用的数据</template>
      </n-tag>
    </n-space>

    <n-grid :cols="4" :x-gap="12" style="margin-bottom: 16px">
      <n-gi><n-card><n-statistic label="币种数" :value="stat.n" /></n-card></n-gi>
      <n-gi><n-card><n-statistic label="净年化为正 / 能做期现" :value="stat.pos" /></n-card></n-gi>
      <n-gi><n-card><n-statistic label="当前净年化最高" :value="stat.best" /></n-card></n-gi>
      <n-gi><n-card><n-statistic label="已采样轮数" :value="data ? data.rounds : '-'" /></n-card></n-gi>
    </n-grid>

    <n-card title="资金费率榜（能做期现的排前面，点击行看各所历史）" style="margin-bottom: 16px">
      <template #header-extra>
        <n-space align="center">
          <n-input v-model:value="keyword" size="small" placeholder="搜索币种，如 LINK" clearable style="width: 160px" />
          <n-text depth="3">只看主流币</n-text>
          <n-switch v-model:value="onlyMajor" :disabled="!!keyword.trim()" />
          <n-text depth="3">只看能做期现</n-text>
          <n-switch v-model:value="onlyDoable" />
          <n-text depth="3">隐藏周期未知</n-text>
          <n-switch :value="!showUnknown" @update:value="(v) => (showUnknown = !v)" />
          <n-select v-model:value="hlMinVlm" :options="VLM_OPTIONS" size="small" style="width: 170px" />
        </n-space>
      </template>
      <n-data-table
        :columns="columns" :data="rows" :row-key="(r) => r.base" :row-props="rowProps"
        :max-height="520" size="small" :scroll-x="900"
      />
      <n-text depth="3" style="font-size: 12px; display: block; margin-top: 8px">
        ⚠ = 该所没有返回结算周期，按 8h 估算（目前 bitget 是这种情况）。<b>hyperliquid</b> 是链上永续、每小时结算，没有现货，所以它那一列只参与“跨所年化差”，不会被选作期现；
        “薄”= 它的 24h 成交额低于你设的门槛。<b>排序</b>：先放“能做期现且可信”的（按净年化），再放“可疑”的（标“单一来源”= 做期现的那一家以外，没有第二家 CEX 给出非默认、同为正的真实费率来印证；标“异常”= 费率年化超过 200%），最后是不能做期现的；“当前净年化最高”和“净年化为正”的统计只算可信的。okx / gate / bitget 暂时没有取成交额（要多发请求，gate 本来就容易超时），所以只有 HL 有这一列。带删除线和“默认”的数字，是交易所的固定基准费率，不计入机会；斜体变淡并带“N分前”的，是该所本轮取数失败、沿用的旧数据。数据每 2 分钟采一轮，页面每 10 秒刷新。
      </n-text>
    </n-card>

    <n-card :title="selected + ' 各所资金费率年化走势（约最近 24 小时，每 2 分钟一个点）'">
      <v-chart :option="chartOption" autoresize style="height: 320px" />
    </n-card>

    <n-text v-if="data" depth="3" style="display: block; margin-top: 12px; font-size: 12px">
      最后采样 {{ data.last_at || '-' }}。bybit、binance 在当前代理节点下被地区限制（403 / 451），未纳入；Hyperliquid 取自它的公开接口（不需要账户）。
    </n-text>
  </div>
</template>
