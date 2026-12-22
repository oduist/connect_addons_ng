import {createFromSource} from 'fumadocs-core/search/server';
import {source} from '../../generated/source';

export const dynamic = 'force-static';
export const GET = createFromSource(source).staticGET;
