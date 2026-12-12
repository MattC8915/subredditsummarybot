import {defaultRoundup, roundupReducer, SET_ROUNDUP_POSTS, isQueueablePost} from './SubredditConfigContext';

test('accepts direct-link roundup posts without enrichment metadata', () => {
  const post = {id: 'post1', title: 'A &amp; B', url: 'https://www.youtube.com/watch?v=example', score: 4};
  const next = roundupReducer(defaultRoundup, {type: SET_ROUNDUP_POSTS, rid: '1', payload: {
    matchers: [{id: 2, priority: 1, sort: 'upvotes'}], posts: [{post, matcher: {id: 2}}]
  }});
  expect(next.roundups['1'].posts[2][0].title).toBe('A & B');
  expect(isQueueablePost(post)).toBe(true);
});
