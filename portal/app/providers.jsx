'use client';
import {RootProvider} from 'fumadocs-ui/provider/next';
import {useStaticSearch} from 'fumadocs-core/search/client/orama-static';
import {
  SearchDialog, SearchDialogContent, SearchDialogClose, SearchDialogHeader,
  SearchDialogIcon, SearchDialogInput, SearchDialogList, SearchDialogOverlay,
} from 'fumadocs-ui/components/dialog/search';

function Search(props) {
  const search = useStaticSearch({from: '/search.json'});
  return (
    <SearchDialog {...props} {...search}>
      <SearchDialogOverlay />
      <SearchDialogContent>
        <SearchDialogHeader>
          <SearchDialogIcon /><SearchDialogInput /><SearchDialogClose />
        </SearchDialogHeader>
        <SearchDialogList />
      </SearchDialogContent>
    </SearchDialog>
  );
}

export function Providers({children}) {
  return <RootProvider theme={{defaultTheme: 'dark'}} search={{SearchDialog: Search}}>{children}</RootProvider>;
}
