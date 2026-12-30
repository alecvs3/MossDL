//! Zero-cost observation hook for `gpui-kit` `test-support` & `driver`.
//!
//! When built with `--features test-support` or `--features driver`, wraps
//! identified elements in `gpui_kit::base::test_support::Observed<E>` so they
//! expose native GPUI layout bounds, visibility, focus, and accessibility
//! properties to headless tests and `GPUI_KIT_DRIVER`. In plain release builds
//! this compiles away completely.

use gpui_kit::{Div, Stateful};

#[cfg(feature = "test-support")]
pub type ObservedStatefulDiv = gpui_kit::base::test_support::Observed<Stateful<Div>>;

#[cfg(not(feature = "test-support"))]
pub type ObservedStatefulDiv = Stateful<Div>;

pub trait ObserveExt: Sized {
    type Output;
    fn observe(self) -> Self::Output;
}

#[cfg(feature = "test-support")]
impl<E> ObserveExt for E
where
    E: gpui_kit::base::TestSupportExt,
{
    type Output = gpui_kit::base::test_support::Observed<E>;

    #[inline]
    fn observe(self) -> Self::Output {
        self.test_support()
    }
}

#[cfg(not(feature = "test-support"))]
impl<E> ObserveExt for E {
    type Output = Self;

    #[inline]
    fn observe(self) -> Self::Output {
        self
    }
}
