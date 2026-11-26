// About: who made TokenRidge, its version and licence, and where the guide is.
import { DOCS_URL, LICENSE_URL } from "../constants";

const CREATOR = { name: "İsmail Bahadır Soylu", linkedin: "https://www.linkedin.com/in/ibsoylu" };

export function AboutPage() {
  return (
    <>
      <div className="page-head">
        <div>
          <h1>About TokenRidge</h1>
          <div className="muted">Benchmarks OpenAI-compatible model servers and compares results.</div>
        </div>
      </div>
      <div className="card stack about">
        <div className="about-row">
          <span className="label">Created by</span>
          <span>
            <b>{CREATOR.name}</b> ·{" "}
            <a href={CREATOR.linkedin} target="_blank" rel="noreferrer">
              LinkedIn ↗
            </a>
          </span>
        </div>
        <div className="about-row">
          <span className="label">Version</span>
          <span className="mono">{__APP_VERSION__}</span>
        </div>
        <div className="about-row">
          <span className="label">Guide</span>
          <span>
            <a href={DOCS_URL} target="_blank" rel="noreferrer">
              {DOCS_URL.replace("https://", "")} ↗
            </a>
          </span>
        </div>
        <div className="about-row">
          <span className="label">Licence</span>
          <span>
            <a href={LICENSE_URL} target="_blank" rel="noreferrer">
              Sustainable Use License 1.0 ↗
            </a>
          </span>
        </div>
        <div className="about-row">
          <span className="label">Third-party data</span>
          <span>
            Built-in prompt sets: MT-Bench (FastChat, Apache-2.0) and HumanEval (OpenAI, MIT). Their notices are in{" "}
            <span className="mono">THIRD_PARTY_NOTICES.md</span>.
          </span>
        </div>
        <div className="about-row">
          <span className="label">Third-party software</span>
          <span>
            Open-source packages in this page:{" "}
            <a href="/third-party-licenses.txt" target="_blank" rel="noreferrer">
              names, versions and licences ↗
            </a>
            . The server's packages (including psycopg, LGPL-3.0) are listed in{" "}
            <span className="mono">THIRD_PARTY_NOTICES.md</span>.
          </span>
        </div>
      </div>
    </>
  );
}
