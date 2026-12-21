import {DocsLayout} from 'fumadocs-ui/layouts/docs';
import {source} from '../../generated/source';

export default function GuideLayout({children}) {
  return (
    <DocsLayout tree={source.pageTree} nav={{title: <span className="brand">Oduist Connect</span>, url: '/'}}>
      {children}
    </DocsLayout>
  );
}
