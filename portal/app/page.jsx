import '@fontsource-variable/space-grotesk';
import './table.css';
import modules from '../generated/elements.json';
import {PeriodicTable} from './table';

export const metadata = {title: 'Connect Alchemy · Oduist Connect documentation', alternates: {canonical: '/'}};

export default function Home() {
  return <PeriodicTable modules={modules} />;
}
