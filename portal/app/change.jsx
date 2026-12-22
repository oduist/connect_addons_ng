const repo = 'https://github.com/oduist/connect_addons_ng';

export function Change({sha, date, pr}) {
  return <div className="change" id={'commit-' + sha}>
    <time dateTime={date}>{date}</time>
    {pr && <a href={repo + '/pull/' + pr}>PR #{pr}</a>}
    <a href={repo + '/commit/' + sha}>{sha.slice(0, 8)}</a>
  </div>;
}
