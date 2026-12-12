import {shouldShowNavBar, shouldRedirectToWelcome} from './App';

test('welcome and password recovery do not show account navigation', () => {
  window.history.replaceState({}, '', '/welcome/login');
  expect(shouldShowNavBar()).toBe(false);
  window.history.replaceState({}, '', '/passwordReset/example');
  expect(shouldShowNavBar()).toBe(false);
});

test('public roundups do not redirect to welcome', () => {
  window.history.replaceState({}, '', '/roundups/1');
  expect(shouldShowNavBar()).toBe(true);
  expect(shouldRedirectToWelcome()).toBe(false);
});
