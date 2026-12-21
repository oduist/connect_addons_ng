import './global.css';
import {DocsLayout} from 'fumadocs-ui/layouts/docs';
import {source} from '../generated/source';
import {Providers} from './providers';

export const metadata = {
  metadataBase: new URL('https://connect.docs.oduist.com'),
  title: {template: '%s | Oduist Connect', default: 'Oduist Connect'},
};

export default function Layout({children}) {
  return (
    <html lang="en" suppressHydrationWarning>
      <body className="flex flex-col min-h-screen">
        <Providers>
          <DocsLayout tree={source.pageTree} nav={{title: <span className="brand">Oduist Connect</span>, url: '/'}}>
            {children}
          </DocsLayout>
        </Providers>
      </body>
    </html>
  );
}
