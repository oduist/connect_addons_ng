import './global.css';
import {Providers} from './providers';

export const metadata = {
  metadataBase: new URL('https://connect.docs.oduist.com'),
  title: {template: '%s | Oduist Connect', default: 'Oduist Connect'},
};

export default function Layout({children}) {
  return (
    <html lang="en" suppressHydrationWarning>
      <body className="flex flex-col min-h-screen">
        <Providers>{children}</Providers>
      </body>
    </html>
  );
}
