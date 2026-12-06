import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { InstitutionBadges } from './InstitutionBadges'

describe('InstitutionBadges', () => {
  it('renders disclosure scope, comparability, lower-bound and confidence semantics together', () => {
    const html = renderToStaticMarkup(<InstitutionBadges
      disclosureScopeFamily="COMPANY_HOLDER"
      scopeComparable={false}
      lowerBound
      confidence="RULE_MEDIUM"
      observationStatus="OUT_OF_DISCLOSED_SCOPE"
    />)

    expect(html).toContain('公司股东披露')
    expect(html).not.toContain('>COMPANY_HOLDER<')
    expect(html).toContain('口径不可比')
    expect(html).toContain('已观察下限')
    expect(html).toContain('中等规则')
    expect(html).toContain('超出披露范围')
  })

  it('renders a canonical disclosure scope in Chinese while retaining unknown fallbacks', () => {
    const known = renderToStaticMarkup(<InstitutionBadges disclosureScope="COMPANY_TOP10_FLOAT_HOLDERS" />)
    const unknown = renderToStaticMarkup(<InstitutionBadges disclosureScope="FUTURE_SCOPE" />)

    expect(known).toContain('公司前十大流通股东')
    expect(unknown).toContain('FUTURE_SCOPE')
  })
})
