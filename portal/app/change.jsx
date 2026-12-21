import history from '../generated/history.json';
import {moduleFiles} from '../history.mjs';

const repo = 'https://github.com/oduist/connect_addons_ng';

export function Change({sha, name}) {
  const change = history[sha];
  const {date, pr, body} = change;
  const files = name ? moduleFiles(change, name) : change.files;
  return <section className="change" id={'commit-' + sha}>
    <div>
      <time dateTime={date}>{date}</time>
      {pr && <a href={repo + '/pull/' + pr}>PR #{pr}</a>}
      <a href={repo + '/commit/' + sha}>{sha.slice(0, 8)}</a>
      {name && <a href={'/changelog/#commit-' + sha}>Full change</a>}
    </div>
    <details>
      <summary>Details · {files.length} {files.length === 1 ? 'file' : 'files'}</summary>
      {body && <p>{body}</p>}
      <a href={pr ? repo + '/pull/' + pr + '/files' : repo + '/commit/' + sha}>View diff on GitHub</a>
      <ul>{files.map(file => <li key={file}>{file}</li>)}</ul>
    </details>
  </section>;
}
