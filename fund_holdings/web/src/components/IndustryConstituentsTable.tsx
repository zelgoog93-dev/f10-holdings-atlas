import { useMemo } from 'react'
import type { QuadrantRow } from '../domain'
import { formatCurrencyYi, formatNumber, formatPercent, signedNumber } from '../format'

const signedMaybe = (value: number | null): string => (value === null ? '-' : signedNumber(value))

interface IndustryConstituentsTableProps {
  rows: QuadrantRow[]
  onOpenStock: (row: QuadrantRow) => void
}

const sortKey = (row: QuadrantRow): number =>
  row.migrationStrength === null ? Number.POSITIVE_INFINITY : -row.migrationStrength

/**
 * Constituent stocks of the selected industry, ranked by the fund
 * enter/exit ratio.  "进出" here is the top-10 migration family and is
 * counted in product counts only (no amounts are estimated for entries/exits).
 */
export const IndustryConstituentsTable = ({ rows, onOpenStock }: IndustryConstituentsTableProps) => {
  const sorted = useMemo(
    () => [...rows].sort((left, right) => sortKey(left) - sortKey(right)),
    [rows],
  )
  return <div className="table-scroll constituents-scroll">
    <table className="continuity-table constituents-table" aria-label="行业成分股（按基金进出占比排序）">
      <thead>
        <tr>
          <th>股票</th>
          <th>持有产品数</th>
          <th>增持 / 减持</th>
          <th>新进 / 退出</th>
          <th>进出占比</th>
          <th>净广度</th>
          <th>严格可观测净额</th>
          <th>金额覆盖</th>
          <th>披露持股占流通</th>
          <th>质量</th>
        </tr>
      </thead>
      <tbody>
        {sorted.length ? sorted.map((row) => (
          <tr key={row.id} className="constituent-row" onClick={() => onOpenStock(row)}>
            <td><button className="table-link" type="button" onClick={() => onOpenStock(row)}>{row.name || row.id}</button><small className="constituent-code">{row.id}</small></td>
            <td className="number-range">{formatNumber(row.holderProductCount)}</td>
            <td className="number-range">{formatNumber(row.addProductCount)} / {formatNumber(row.reduceProductCount)}</td>
            <td className="number-range">{formatNumber(row.enteredProductCount)} / {formatNumber(row.exitedProductCount)}</td>
            <td className={row.migrationStrength === null ? '' : (row.migrationStrength >= 0 ? 'is-positive' : 'is-negative')}>{row.migrationStrength === null ? '-' : formatPercent(row.migrationStrength)}</td>
            <td className={row.netBreadthProduct === null ? '' : (row.netBreadthProduct >= 0 ? 'is-positive' : 'is-negative')}>{signedMaybe(row.netBreadthProduct)}</td>
            <td className="number-range">{formatCurrencyYi(row.netCapitalFlowQfq)}</td>
            <td className="number-range">{row.observableFlowCoverage === null ? '-' : formatPercent(row.observableFlowCoverage)}</td>
            <td className="number-range">{row.top10DisclosedSharesPctCirculatingShares === null ? '-' : formatPercent(row.top10DisclosedSharesPctCirculatingShares)}</td>
            <td>{row.holdingQualityGrade || row.quality || '-'}</td>
          </tr>
        )) : <tr><td className="institution-table-empty" colSpan={10}>当前筛选无成分股数据</td></tr>}
      </tbody>
    </table>
  </div>
}
