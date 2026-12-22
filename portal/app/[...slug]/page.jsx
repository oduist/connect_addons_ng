import {Change} from '../change';
import {notFound} from 'next/navigation';
import {DocsPage, DocsTitle, DocsBody} from 'fumadocs-ui/layouts/docs/page';
import components from 'fumadocs-ui/mdx';
import {Tabs, Tab} from 'fumadocs-ui/components/tabs';
import {Callout} from 'fumadocs-ui/components/callout';
import {source} from '../../generated/source';

export const dynamicParams = false;
export function generateStaticParams() {
  return source.generateParams();
}

async function current(params) {
  const page = source.getPage((await params).slug ?? []);
  if (!page) notFound();
  return page;
}

export async function generateMetadata({params}) {
  const page = await current(params);
  return {title: page.data.title, alternates: {canonical: page.url}};
}

export default async function Page({params}) {
  const {data} = await current(params);
  const Content = data.body;
  return (
    <DocsPage toc={data.toc}>
      <DocsTitle>{data.title}</DocsTitle>
      <DocsBody><Content components={{...components, Change, Tabs, Tab, Callout}} /></DocsBody>
    </DocsPage>
  );
}
