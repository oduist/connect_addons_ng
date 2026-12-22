import {DocsLayout} from 'fumadocs-ui/layouts/docs';
import {Brand, ThemeSwitch} from '../branding';
import {source} from '../../generated/source';

export default function GuideLayout({children}) {
  return (
    <DocsLayout tree={source.pageTree} themeSwitch={{enabled: false}}
      nav={{title: <Brand/>, url: '/', children: <ThemeSwitch/>}}>
      {children}
    </DocsLayout>
  );
}
