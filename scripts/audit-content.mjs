import { readFileSync, existsSync } from 'node:fs';
const load = name => JSON.parse(readFileSync(new URL(`../data/${name}.json`, import.meta.url)));
const site=load('site'), context=load('project_context'), repositories=load('projects'), music=load('music_catalog');
const experiments=load('experiments'), motion=load('in-motion'), library=load('library'), timeline=load('timeline');
const content=load('content_catalog'), graph=load('entities'), search=load('search_index'), milestones=load('milestones');
const errors=[];
const assert=(condition,message)=>{if(!condition)errors.push(message)};
const required=(record,fields,collection)=>fields.forEach(field=>assert(record[field]!==undefined,`${collection}/${record.slug||record.name||record.title}: missing ${field}`));
const unique=(records,field,collection)=>{const values=records.map(record=>record[field]).filter(Boolean);assert(new Set(values).size===values.length,`${collection}: duplicate ${field}`)};
const equalValue=(left,right)=>{
  if(left===right)return true;
  if(typeof left!==typeof right||left===null||right===null||typeof left!=='object')return false;
  if(Array.isArray(left)!==Array.isArray(right))return false;
  if(Array.isArray(left))return left.length===right.length&&left.every((item,index)=>equalValue(item,right[index]));
  const leftKeys=Object.keys(left),rightKeys=Object.keys(right);
  return leftKeys.length===rightKeys.length&&leftKeys.every(key=>Object.hasOwn(right,key)&&equalValue(left[key],right[key]));
};
const casefold=value=>String(value).toLowerCase().replaceAll('ß','ss');
const routeFile=path=>{const clean=path.split('#')[0];return clean.endsWith('/')?`${clean.slice(1)}index.html`:clean.slice(1)};

context.forEach(record=>required(record,['id','slug','title','status','kind','summary','purpose','overview','facts','technologies','architecture','concerns','represents','themes','relationships'],'project_context'));
repositories.forEach(record=>required(record,['id','name','description','language','languages','topics','updated_at','url','readme_excerpt','featured','metrics','relationships'],'projects'));
music.albums.forEach(album=>{
  required(album,['id','slug','path','title','year','status','description','themes','track_count','total_runtime','tracks','relationships'],'music_catalog');
  assert(album.track_count===album.tracks.length,`music_catalog/${album.slug}: track_count does not match tracks`);
  if(album.tracks.length){
    assert(album.tracks.every(track=>track.audio?.toLocaleLowerCase().endsWith('.flac')&&track.cover&&track.lyrics),`music_catalog/${album.slug}: every track must reference FLAC, PNG, and LRC media`);
    const locallyResolved=album.tracks.filter(track=>!track.media_deployed_externally);
    assert(locallyResolved.every(track=>track.duration_seconds!==null&&track.duration!==null),`music_catalog/${album.slug}: local FLAC runtime extraction is incomplete`);
    if(locallyResolved.length===album.tracks.length){
      const runtime=album.tracks.reduce((total,track)=>total+track.duration_seconds,0);
      assert(Math.abs(runtime-album.total_runtime_seconds)<0.01,`music_catalog/${album.slug}: total runtime is not synchronized with tracks`);
    }
  }
  album.tracks.forEach(track=>required(track,['id','track','slug','title','path','audio','cover','lyrics','duration_seconds','duration','media_deployed_externally','previous','next','themes','relationships'],`music_catalog/${album.slug}`));
  unique(album.tracks,'track',`music_catalog/${album.slug}`); unique(album.tracks,'slug',`music_catalog/${album.slug}`);
});
experiments.forEach(record=>required(record,['id','slug','title','type','status','summary','structure','themes','relationships'],'experiments'));
motion.forEach(record=>required(record,['title','status','domain','summary','path'],'in-motion'));
timeline.forEach(record=>required(record,['id','period','title','type','status','description','path','relationships'],'timeline'));
content.entries.forEach(record=>required(record,['id','slug','title','collection','status','summary','themes','relationships','body','path'],'content_catalog'));
milestones.forEach(record=>required(record,['id','type','title','status','year','summary','themes','relationships'],'milestones'));
library.collections.forEach(record=>required(record,['slug','title','description','status'],'library'));

unique(context,'id','project_context'); unique(milestones,'id','milestones'); unique(repositories,'id','projects'); unique(music.albums,'id','music_catalog'); unique(content.entries,'id','content_catalog'); unique(graph.entities,'id','entities');
assert(site.navigation.some(item=>item.path==='/contact/'),'navigation: missing Contact');
assert(/^https:\/\/github\.com\/[a-z0-9-]+\/?$/i.test(site.github),'contact: invalid GitHub profile');
assert(!site.email || /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(site.email),'contact: invalid email');
assert(site.navigation.some(item=>item.path==='/in-motion/'),'navigation: missing In Motion');
const genericMotionTitles=new Set(motion.filter(item=>item.path==='/projects/').map(item=>item.title.toLocaleLowerCase()));
context.forEach(record=>assert(!genericMotionTitles.has(record.title.toLocaleLowerCase()),`project_context/${record.slug}: duplicates a current-focus record without a dedicated detail page`));
assert(repositories.every(repo=>!repo.fork&&!repo.archived),'projects: forks or archived repositories must be excluded');
for(let index=1;index<repositories.length;index+=1)assert(repositories[index-1].updated_at>=repositories[index].updated_at,'projects: repositories are not sorted by updated_at descending');
const entityById=new Map(graph.entities.map(entity=>[entity.id,entity]));
const entityIds=new Set(entityById.keys());
const repoById=new Map();
for(const repo of repositories){
  repoById.set(repo.id,repo);
  const expectedType=Object.hasOwn(repo,'type')?repo.type:'repository';
  assert(expectedType==='repository',`projects/${repo.id}: expected type repository, got ${expectedType}`);
  const entity=entityById.get(repo.id);
  assert(entity,`entities: missing repository ${repo.id} from projects.json`);
  if(!entity)continue;
  assert(entity.type===expectedType,`entities/${repo.id}: type does not match projects.json`);
  const expectedFields={
    name:repo.name,
    title:Object.hasOwn(repo,'title')?repo.title:repo.name,
    description:repo.description,
    summary:Object.hasOwn(repo,'summary')?repo.summary:(Object.hasOwn(repo,'description')?repo.description:''),
    url:repo.url,
    path:Object.hasOwn(repo,'path')?repo.path:'',
    language:repo.language,
    languages:repo.languages,
    topics:repo.topics,
    themes:Object.hasOwn(repo,'themes')?repo.themes:[],
    updated_at:repo.updated_at,
    readme_excerpt:repo.readme_excerpt,
    featured:repo.featured,
    metrics:repo.metrics,
  };
  for(const [field,expected] of Object.entries(expectedFields)){
    assert(equalValue(entity[field],expected),`entities/${repo.id}: stale ${field} (does not match projects.json)`);
  }
}
for(const entity of graph.entities){
  if(entity.type==='repository'&&!repoById.has(entity.id)){
    errors.push(`entities/${entity.id}: stale repository not present in projects.json`);
  }
}
const edgeKeys=new Set();
graph.edges.forEach(edge=>{
  assert(entityIds.has(edge.source),`entities: missing edge source ${edge.source}`);
  assert(entityIds.has(edge.target),`entities: missing edge target ${edge.target}`);
  assert(edge.source!==edge.target,`entities: self relationship ${edge.source}`);
  const key=`${edge.source}|${edge.type}|${edge.target}`; assert(!edgeKeys.has(key),`entities: duplicate relationship ${key}`); edgeKeys.add(key);
});
unique(search.records,'id','search');
unique(search.records,'path','search');
const searchById=new Map(search.records.map(record=>[record.id,record]));
search.records.forEach(record=>assert(entityIds.has(record.id),`search: unknown entity ${record.id}`));
const seenSearchPaths=new Set();
const expectedSearchRepos=new Map();
for(const item of graph.entities){
  if(!item.path||item.type==='milestone'||seenSearchPaths.has(item.path))continue;
  seenSearchPaths.add(item.path);
  if(item.type!=='repository')continue;
  const related=[...new Set([...(item.relationships||[]),...(item.incoming_relationships||[])]
    .filter(rel=>rel.target!==item.id&&rel.path!==item.path)
    .map(rel=>rel.title))];
  const summary=item.summary||'';
  const themes=item.themes||[];
  expectedSearchRepos.set(item.id,{
    id:item.id,
    type:item.type,
    title:item.title,
    summary,
    path:item.path,
    themes,
    related,
    search_text:casefold([item.title,summary,...themes,...related].join(' ')),
  });
}
for(const [id,expected] of expectedSearchRepos){
  const actual=searchById.get(id);
  assert(actual,`search: missing repository ${id}`);
  if(!actual)continue;
  for(const field of ['type','title','summary','path','themes','related','search_text']){
    assert(equalValue(actual[field],expected[field]),`search/${id}: stale ${field} (does not match entities.json)`);
  }
}
for(const record of search.records){
  if(record.type==='repository'&&!expectedSearchRepos.has(record.id)){
    errors.push(`search/${record.id}: stale repository not present in deduplicated entities.json`);
  }
}
const linkedRoutes=[...site.navigation.map(item=>item.path),...context.map(item=>item.path).filter(Boolean),...music.albums.map(item=>item.path),...music.albums.flatMap(album=>album.tracks.map(track=>track.path)),...content.entries.map(item=>item.path),...experiments.map(item=>item.path).filter(Boolean)];
for(const path of new Set(linkedRoutes)){
  const fileUrl=new URL(`../${routeFile(path)}`,import.meta.url);
  assert(existsSync(fileUrl),`route: ${path} has no HTML entry point`);
  if(!existsSync(fileUrl))continue;
  const html=readFileSync(fileUrl,'utf8');
  const cleanPath=path.split('#')[0];
  const canonical=`https://dev-timo.com${cleanPath}`;
  assert((html.match(/property="og:image"/g)||[]).length===1,`route: ${path} must contain exactly one og:image`);
  assert(html.includes(`<link rel="canonical" href="${canonical}">`),`route: ${path} has an incorrect canonical URL`);
  assert(/<meta name="description" content="[^"]+">/.test(html),`route: ${path} is missing a description`);
  assert(/<meta property="og:title" content="[^"]+">/.test(html),`route: ${path} is missing an Open Graph title`);
  assert(!html.includes('<title>Timo Schmidt — A digital ecosystem</title>'),`route: ${path} still uses the generic shell title`);
}
if(errors.length){console.error(errors.map(error=>`- ${error}`).join('\n'));process.exit(1)}
const tracks=music.albums.reduce((total,album)=>total+album.track_count,0);
console.log(`Content audit passed: ${graph.entities.length} entities, ${graph.edges.length} relationships, ${content.entries.length} Markdown entries, ${music.albums.length} albums, ${tracks} tracks.`);
