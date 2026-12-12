import type { Brief, Confidence, Metric } from "../lib/api";

const ADZUNA_SOURCE = "https://www.adzuna.co.uk/";
const UTC_DATE = new Intl.DateTimeFormat("en-US", {
  year: "numeric", month: "short", day: "numeric", timeZone: "UTC",
});

function money(value: string | null | undefined, currency: string) {
  return value == null ? "Unavailable" : `${currency} ${value.replace(/\B(?=(\d{3})+(?!\d))/g, ",")}`;
}

function metricName(key: string) {
  const names: Record<string, string> = {
    volume: "Unique relevant postings", recent_7: "Last 7 days", recent_14: "Last 14 days",
    recent_30: "Last 30 days", disclosure: "Confirmed pay disclosure", median: "Median annual pay",
    q1: "25th percentile", q3: "75th percentile", skills_unavailable: "Skill evidence unavailable",
  };
  return names[key] ?? key.replace(/^(skill|employer)\//, "");
}

function ConfidenceTag({ confidence }: { confidence: Confidence }) {
  return <span className={`confidence confidence-${confidence.toLowerCase()}`}>{confidence}</span>;
}

function download(filename: string, text: string, type: string) {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1_000);
}

function MetricEvidence({ metric }: { metric: Metric }) {
  return (
    <details className="metric-evidence">
      <summary>{metricName(metric.key)} <span>{metric.ids.length} of {metric.denominator}</span><ConfidenceTag confidence={metric.confidence} /></summary>
      {metric.ids.length
        ? <ul className="evidence-ids" aria-label="Supporting posting IDs">{metric.ids.map((id) => <li key={id}><code>{id}</code></li>)}</ul>
        : <p>No supporting postings.</p>}
    </details>
  );
}

export default function Report({ brief, markdown, partial, onRestart }: {
  brief: Brief; markdown: string; partial: boolean; onRestart: () => void;
}) {
  const { notes, stats, outlook, recommendations } = brief;
  const metrics = new Map(stats.metrics.map((metric) => [metric.key, metric]));
  const skillMetrics = stats.metrics.filter((metric) => metric.key.startsWith("skill/"));
  const employers = stats.metrics.filter((metric) => metric.key.startsWith("employer/"));
  const disclosure = metrics.get("disclosure")?.value;
  const median = metrics.get("median")?.value;
  const firstQuartile = metrics.get("q1")?.value;
  const thirdQuartile = metrics.get("q3")?.value;
  const hasQuartiles = firstQuartile != null && thirdQuartile != null && median != null;
  const asOf = UTC_DATE.format(new Date(notes.as_of));

  return (
    <article className="report" aria-labelledby="report-title">
      <header className="report-header">
        <div className="report-toolbar">
          <span className="report-date"><time dateTime={notes.as_of}>{asOf}</time> · UTC</span>
          <button type="button" className="quiet-button" onClick={onRestart}>New scan <span aria-hidden="true">↗</span></button>
        </div>
        <h1 id="report-title">{notes.scope.role ?? "Hiring market"}</h1>
        <p className="report-location">{notes.scope.location ?? "Location unavailable"}</p>
        <p className="report-summary">{brief.summary}</p>
        <div className="download-actions">
          <button type="button" className="submit" onClick={() => download("brief.json", JSON.stringify(brief, null, 2) + "\n", "application/json")}>Download JSON</button>
          <button type="button" className="quiet-button" onClick={() => download("brief.md", markdown, "text/markdown;charset=utf-8")}>Download Markdown</button>
        </div>
      </header>

      {partial && (
        <aside className="partial-warning" aria-label="Partial results">
          <strong>Partial results</strong>
          <p>{notes.warnings.find((warning) => warning !== "This brief is based on a partial run.") ?? "Some evidence was unavailable. Review the run notes before using these findings."}</p>
        </aside>
      )}

      <section className="outlook" aria-labelledby="outlook-title">
        <div><h2 id="outlook-title">Hiring outlook</h2><strong>{outlook.label}</strong></div>
        <p>{outlook.reason}</p>
      </section>

      <dl className="report-figures" aria-label="Key market figures">
        <div><dt>Relevant postings</dt><dd>{stats.matched}</dd><span>{stats.analysed} analysed</span></div>
        <div><dt>Median annual pay</dt><dd>{money(median, stats.currency)}</dd><span>{stats.comparable_count} comparable</span></div>
        <div><dt>Confirmed pay disclosure</dt><dd>{disclosure == null ? "Unavailable" : `${disclosure}%`}</dd><span>{stats.disclosure_count} of {stats.matched} postings</span></div>
      </dl>

      <div className="report-columns">
        <section className="report-section" aria-labelledby="pay-title">
          <h2 id="pay-title">Advertised pay</h2>
          {hasQuartiles ? (
            <dl className="pay-figures">
              <div><dt>25th percentile</dt><dd>{money(firstQuartile, stats.currency)}</dd></div>
              <div><dt>Median</dt><dd>{money(median, stats.currency)}</dd></div>
              <div><dt>75th percentile</dt><dd>{money(thirdQuartile, stats.currency)}</dd></div>
            </dl>
          ) : <p>Pay quartiles unavailable. At least three comparable postings are required.</p>}
          <p className="section-note">Amounts are annualized. Unverified units, currencies, and estimates are excluded.</p>
        </section>
        <section className="report-section" aria-labelledby="skills-title">
          <h2 id="skills-title">Most requested skills</h2>
          {skillMetrics.length ? (
            <ul className="skill-list">
              {skillMetrics.map((metric) => (
                <li key={metric.key}>
                  <div><strong>{metricName(metric.key)}</strong><span>{metric.ids.length} / {metric.denominator}</span></div>
                  <meter aria-label={`${metricName(metric.key)}: ${metric.ids.length} of ${metric.denominator} snippets`}
                    min={0} max={metric.denominator} value={metric.ids.length} />
                </li>
              ))}
            </ul>
          ) : <p>No ranked skills are available from the analysed snippets.</p>}
        </section>
      </div>

      <div className="report-columns">
        <section className="report-section" aria-labelledby="employers-title">
          <h2 id="employers-title">Top named employers</h2>
          {employers.length ? (
            <ul className="employer-list">{employers.map((metric) => (
              <li key={metric.key}><span>{metricName(metric.key)}</span><strong>{metric.ids.length} of {metric.denominator}</strong></li>
            ))}</ul>
          ) : <p>No named employers available.</p>}
        </section>
        <section className="report-section" aria-labelledby="recommendations-title">
          <h2 id="recommendations-title">Recommendations</h2>
          <dl className="recommendations">
            <div><dt>Suggested title</dt><dd>{recommendations.title}</dd></div>
            <div><dt>Annual pay band</dt><dd>{recommendations.annual_band
              ? `${money(recommendations.annual_band[0], stats.currency)} to ${money(recommendations.annual_band[1], stats.currency)}`
              : "Unavailable"}</dd></div>
            <div><dt>Skills to lead with</dt><dd>{recommendations.skills.join(", ") || "Unavailable"}</dd></div>
          </dl>
          {recommendations.caveat && <p className="section-note">{recommendations.caveat}</p>}
        </section>
      </div>

      <section className="report-section" aria-labelledby="insights-title">
        <h2 id="insights-title">Evidence-backed findings</h2>
        <ul className="insights">
          {brief.insights.map((insight) => (
            <li key={insight.metric_key}><p>{insight.text}</p><span>{insight.count} supporting postings</span><ConfidenceTag confidence={insight.confidence} /></li>
          ))}
        </ul>
      </section>
      <details className="report-disclosure">
        <summary>Metric evidence</summary>
        <div>{stats.metrics.map((metric) => <MetricEvidence key={metric.key} metric={metric} />)}</div>
      </details>
      <details className="report-disclosure">
        <summary>Run notes and search history</summary>
        <div className="run-notes">
          <p>{notes.fetched} fetched · {notes.matched} matched · {notes.analysed} analysed</p>
          {!!notes.warnings.length && <><h3>Warnings</h3><ul>{notes.warnings.map((warning, index) => <li key={index}>{warning}</li>)}</ul></>}
          <h3>Clarification</h3>
          {notes.qa.length ? <dl>{notes.qa.map((entry, index) => <div key={index}><dt>{entry.question}</dt><dd>{entry.answer}</dd></div>)}</dl>
            : <p>No clarification requested.</p>}
          <h3>Search attempts</h3>
          <ul>{notes.attempts.map(({ query, received, added, error }, index) => (
            <li key={index}>{query.title} · {query.location} · {query.days} days · page {query.page} · {received} fetched · {added} added{error && ` · ${error}`}</li>
          ))}</ul>
          <h3>Assumptions</h3>
          <ul>{notes.assumptions.map((assumption) => <li key={assumption}>{assumption}</li>)}</ul>
        </div>
      </details>
      <footer className="report-source">
        <a href={ADZUNA_SOURCE}>The Adzuna API</a>
        <span>Counts describe matched ads in the sample. Candidate supply is unobserved.</span>
      </footer>
    </article>
  );
}
