/*
    SPDX-FileCopyrightText: 2026 huy-ha
    SPDX-License-Identifier: GPL-3.0-only OR LicenseRef-KDE-Accepted-GPL
*/

// [longtasks] native macOS notifications, the Dock count and the click back into the app (notifier.h)

#include "notifier.h"

#import <AppKit/AppKit.h>
#import <UserNotifications/UserNotifications.h>

static std::function<void(const QString &, const QString &)> s_click;
// a click that arrived before the app's handler was set (the click launched the app): delivered when it is set
static QString s_pendingFilm, s_pendingTask;
static bool s_pending = false;

@interface KdlNotifyDelegate : NSObject <UNUserNotificationCenterDelegate>
@end

@implementation KdlNotifyDelegate
- (void)userNotificationCenter:(UNUserNotificationCenter *)center
    didReceiveNotificationResponse:(UNNotificationResponse *)response
             withCompletionHandler:(void (^)(void))completionHandler
{
    Q_UNUSED(center)
    NSDictionary *info = response.notification.request.content.userInfo;
    const QString film = QString::fromNSString(info[@"film"] ?: @"");
    const QString task = QString::fromNSString(info[@"task"] ?: @"");
    dispatch_async(dispatch_get_main_queue(), ^{
        if (s_click) {
            s_click(film, task);
        } else {
            s_pendingFilm = film;
            s_pendingTask = task;
            s_pending = true;
        }
    });
    completionHandler();
}
- (void)userNotificationCenter:(UNUserNotificationCenter *)center
       willPresentNotification:(UNNotification *)notification
         withCompletionHandler:(void (^)(UNNotificationPresentationOptions))completionHandler
{
    Q_UNUSED(center)
    Q_UNUSED(notification)
    // the app is in front but another film is in view: show it as a banner as well
    completionHandler(UNNotificationPresentationOptionBanner | UNNotificationPresentationOptionList);
}
@end

static KdlNotifyDelegate *s_delegate = nil;

static UNUserNotificationCenter *center()
{
    // the notification centre needs a bundle with an identifier (a dev build run outside its bundle has none)
    if (![[NSBundle mainBundle] bundleIdentifier]) return nil;
    UNUserNotificationCenter *c = [UNUserNotificationCenter currentNotificationCenter];
    if (!s_delegate) {
        // setting the delegate asks nothing of the artist; permission is asked at the first notification (post())
        s_delegate = [[KdlNotifyDelegate alloc] init];
        c.delegate = s_delegate;
    }
    return c;
}

// The delegate must be in place before the app finishes launching, or the click that launched the app is lost.
// A test instance (KDL_INSTANCE set without KDL_NOTIFY_NATIVE=1) never touches the notification centre.
@interface KdlNotifyBoot : NSObject
@end
@implementation KdlNotifyBoot
+ (void)load
{
    [[NSNotificationCenter defaultCenter] addObserverForName:NSApplicationWillFinishLaunchingNotification
                                                      object:nil
                                                       queue:nil
                                                  usingBlock:^(NSNotification *) {
                                                      const char *inst = getenv("KDL_INSTANCE");
                                                      const char *native = getenv("KDL_NOTIFY_NATIVE");
                                                      if (inst && *inst && !(native && strcmp(native, "1") == 0)) return;
                                                      center();
                                                  }];
}
@end

namespace NotifierPlatform {
bool post(const QString &title, const QString &body, const QString &film, const QString &task, const QString &id)
{
    UNUserNotificationCenter *c = center();
    if (!c) return false;
    UNMutableNotificationContent *content = [[UNMutableNotificationContent alloc] init];
    content.title = title.toNSString();
    content.body = body.toNSString();
    content.threadIdentifier = film.toNSString(); // grouped per film in the notification centre
    content.userInfo = @{@"film" : film.toNSString(), @"task" : task.toNSString()};
    UNNotificationRequest *req = [UNNotificationRequest requestWithIdentifier:id.toNSString() content:content trigger:nil];
    // post only once permission is known: the first time, ask, and post from the answer (never before it)
    [c getNotificationSettingsWithCompletionHandler:^(UNNotificationSettings *settings) {
        if (settings.authorizationStatus == UNAuthorizationStatusNotDetermined) {
            [c requestAuthorizationWithOptions:(UNAuthorizationOptionAlert | UNAuthorizationOptionSound | UNAuthorizationOptionBadge)
                             completionHandler:^(BOOL granted, NSError *) {
                                 if (granted) [c addNotificationRequest:req withCompletionHandler:^(NSError *) {}];
                             }];
        } else if (settings.authorizationStatus != UNAuthorizationStatusDenied) {
            [c addNotificationRequest:req withCompletionHandler:^(NSError *) {}];
        }
    }];
    return true;
}

void setBadge(int count)
{
    [[NSApp dockTile] setBadgeLabel:count > 0 ? [NSString stringWithFormat:@"%d", count] : @""];
}

void activate()
{
    [NSApp unhide:nil];
    [NSApp activateIgnoringOtherApps:YES];
}

void setClickHandler(std::function<void(const QString &, const QString &)> f)
{
    // the permission question comes at the first notification, never at start-up
    s_click = std::move(f);
    if (s_pending && s_click) {
        s_pending = false;
        const QString film = s_pendingFilm, task = s_pendingTask;
        dispatch_async(dispatch_get_main_queue(), ^{
            if (s_click) s_click(film, task);
        });
    }
}
}
