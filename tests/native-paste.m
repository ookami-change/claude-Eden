// Named, disposable fixtures only. No VM, general pasteboard, live policy or UI.
#define main WorkspaceApplicationMain
#import "../src/macos/main.m"
#undef main
#include <assert.h>

@interface PasteFixture: WorkspacePanel
@end
@implementation PasteFixture
- (BOOL)valid {return YES;}
@end

// Exercise a real policy stamp without touching a running VM, app or desktop clipboard.
@interface SessionFixture: WorkspacePanel
@property(copy) NSDictionary *ping;
@end
@implementation SessionFixture
- (NSInteger)clipboardRevision {return 81;}
- (void)transmit:(NSDictionary*)message {self.ping=message;}
@end

@interface StartupFixture: SessionFixture
@property NSUInteger sshStarts;
@property NSUInteger clipStarts;
@end
@implementation StartupFixture
- (NSDictionary*)request:(NSArray*)args {
    if([args.firstObject isEqual:@"startup"]){
        if([args.lastObject isEqual:@"ssh"])self.sshStarts++;
        if([args.lastObject isEqual:@"clipboard"])self.clipStarts++;
    }
    return @{@"ok":@YES,@"stamp":PolicyStamp()?:@[]};
}
@end

static void DrainStartup(StartupFixture *panel) {
    dispatch_sync(panel.actions,^{});
    [NSRunLoop.currentRunLoop runUntilDate:[NSDate dateWithTimeIntervalSinceNow:.08]];
    assert(!panel.pendingStartup);
}

static void StartupTests(void) {
    StartupFixture *panel=[StartupFixture new];
    [panel armStartup];[panel startSharing];
    assert(!panel.pendingStartup && !panel.session);
    assert([@"{}" writeToFile:BaseFile(@"startup.json") atomically:YES encoding:NSUTF8StringEncoding error:NULL]);
    [panel armStartup];[panel startSharing];[panel startSharing];
    assert(panel.pendingStartup==2);
    [panel run:@[@"sharing"]];[panel run:@[@"ssh",@"off"]];
    DrainStartup(panel);
    assert(panel.sshStarts==1 && panel.clipStarts==1 && panel.handshakeUntil>0);
    assert([panel.activeMode isEqual:@"off"]);
    [panel tick];
    assert([panel.ping[@"mode"]isEqual:@"both"] && !panel.ping[@"data"]);
    [panel receive:@{@"v":@2,@"id":panel.session,@"ready":@YES,@"fileCopy":@1,@"attachments":@1}];
    assert([panel.activeMode isEqual:@"both"] && panel.fileCopy && panel.attachments && panel.change==81);
    [panel run:@[@"clipboard",@"off"]];[panel startSharing];DrainStartup(panel);
    assert(!panel.session && panel.clipStarts==1 && panel.sshStarts==1);

    panel=[StartupFixture new];[panel armStartup];
    [panel run:@[@"ssh",@"off"]];[panel startSharing];[panel run:@[@"clipboard",@"off"]];
    DrainStartup(panel);
    assert(!panel.session && !panel.sshStarts && panel.clipStarts==1);
    panel=[StartupFixture new];[panel armStartup];
    [panel run:@[@"clipboard",@"off"]];[panel startSharing];DrainStartup(panel);
    assert(!panel.session && panel.sshStarts==1 && !panel.clipStarts);
    panel=[StartupFixture new];[panel armStartup];
    assert([@"changed" writeToFile:BaseFile(@"generation.json") atomically:YES encoding:NSUTF8StringEncoding error:NULL]);
    [panel startSharing];DrainStartup(panel);
    assert(!panel.session && !panel.clipStarts && !panel.sshStarts);
    puts("Startup runs once. Manual choices, revocation and skipped clipboard backlog verified.");
}

static void SessionTests(NSURL *folder) {
    rootPath=[folder.path stringByAppendingPathComponent:@"isolated-vm"];
    NSString *policy=BaseFile(@"permissions.json"),*grants=BaseFile(@"grants.json");
    assert([@"{}" writeToFile:policy atomically:YES encoding:NSUTF8StringEncoding error:NULL]);
    assert([@"{\"clipboard\":[\"example\",\"both\"]}" writeToFile:grants atomically:YES encoding:NSUTF8StringEncoding error:NULL]);
    assert(!chmod(policy.fileSystemRepresentation,0600) && !chmod(grants.fileSystemRepresentation,0600));
    StartupTests();
    SessionFixture *session=[SessionFixture new];
    session.stamp=PolicyStamp();session.epoch=IntegrationEpoch();
    session.mode=@"both";session.session=NSUUID.UUID.UUIDString;
    session.attachments=YES;session.readyUntil=.001;
    NSString *prior=session.session;
    NSDictionary *stale=@{@"v":@2,@"id":prior,@"ready":@YES,@"attachments":@1};
    [session receive:stale];
    assert([session.activeMode isEqual:@"off"] && !session.attachments && session.handshakeUntil>0);
    assert(![session.session isEqual:prior] && [session.ping[@"id"]isEqual:session.session]);
    assert([session.ping[@"mode"]isEqual:@"both"] && !session.ping[@"data"]);
    [session receive:stale];assert([session.activeMode isEqual:@"off"]);
    NSString *unanswered=session.session;
    session.handshakeUntil=.001;[session tick];
    assert(![session.session isEqual:unanswered]);
    [session receive:@{@"v":@2,@"id":session.session,@"ready":@YES,@"attachments":@1}];
    assert([session.activeMode isEqual:@"both"] && session.attachments && !session.handshakeUntil);
    assert(session.change==81);
    session.readyUntil=.001;session.ping=nil;
    assert([@"true" writeToFile:BaseFile(@"emergency.lock") atomically:YES encoding:NSUTF8StringEncoding error:NULL]);
    [session tick];
    assert(!session.session && !session.ping && [session.mode isEqual:@"off"]);
    assert([NSFileManager.defaultManager removeItemAtPath:BaseFile(@"emergency.lock") error:NULL]);
    [session tick];assert(!session.session && !session.ping);
    session.mode=@"both";session.epoch=IntegrationEpoch();session.stamp=PolicyStamp();
    [session handshake];
    assert([@"{}" writeToFile:grants atomically:YES encoding:NSUTF8StringEncoding error:NULL]);
    [session tick];assert(!session.session && !session.ping && [session.mode isEqual:@"off"]);
    puts("Reconnected only a live grant. Ignored old acks, skipped backlog, respected lock and revocation.");
}

int main(void) {
    @autoreleasepool {
        NSURL *folder=[NSURL fileURLWithPath:[NSTemporaryDirectory() stringByAppendingPathComponent:NSUUID.UUID.UUIDString]];
        NSFileManager *fm=NSFileManager.defaultManager;
        assert([fm createDirectoryAtURL:folder withIntermediateDirectories:NO attributes:nil error:NULL]);
        rootPath=folder.path;
        NSURL *first=[folder URLByAppendingPathComponent:@"文 #.txt"];
        NSURL *second=[folder URLByAppendingPathComponent:@"file.bin"];
        NSData *bytes=[NSMutableData dataWithLength:AttachmentChunk+8];
        assert([bytes writeToURL:first atomically:YES] && [bytes writeToURL:second atomically:YES]);
        assert(!ReadAttachment(first,8) && !ReadAttachment(folder,AttachmentLimit));
        NSURL *link=[folder URLByAppendingPathComponent:@"link"];
        assert([fm createSymbolicLinkAtURL:link withDestinationURL:first error:NULL]);
        assert(!ReadAttachment(link,AttachmentLimit));
        WorkspacePaste *paste=[WorkspacePaste new];
        paste.identifier=NSUUID.UUID.UUIDString;paste.ticket=NSUUID.UUID.UUIDString;
        assert(([paste prepareFiles:@[first,second] image:nil]));
        NSDictionary *frame=[paste nextFrame];
        assert([frame[@"step"]isEqual:@"begin"] && [frame[@"items"]count]==2);
        assert([frame[@"items"][0][@"name"]isEqual:first.lastPathComponent]);
        assert(![frame.description containsString:folder.path]);
        for(NSUInteger i=0;i<3;i++){
            frame=[paste nextFrame];
            assert([frame[@"offset"]unsignedIntegerValue]==i*AttachmentChunk);
            NSData *part=[[NSData alloc]initWithBase64EncodedString:frame[@"data"] options:0];
            assert(part.length==(i==2?16:AttachmentChunk));
        }
        assert([[[paste nextFrame]objectForKey:@"step"]isEqual:@"end"]);
        assert(paste.sent && !paste.data && ![paste nextFrame]);
        PasteFixture *controls=[PasteFixture new];
        controls.mode=@"both";controls.session=paste.ticket;
        controls.readyUntil=paste.deadline=NSProcessInfo.processInfo.systemUptime+5;
        __block NSInteger result=0;
        __block BOOL focused=YES;
        paste.current=^BOOL{return focused;};
        paste.completion=^(BOOL ok){result+=ok?1:-1;};
        controls.paste=paste;
        NSDictionary *ack=@{@"v":@2,@"id":paste.ticket,@"paste":paste.identifier,@"staged":@YES};
        [controls receive:@{@"v":@2,@"id":paste.ticket,@"paste":@"stale",@"staged":@YES}];
        assert(result==0);
        [controls receive:ack];[controls receive:ack];assert(result==1);
        focused=NO;controls.paste=paste;[controls receive:ack];assert(result==0);
        focused=YES;controls.mode=@"in";controls.paste=paste;[controls receive:ack];assert(result==-1);
        SessionTests(folder);
        assert([fm removeItemAtURL:folder error:NULL]);
        puts("Attachment framing, single-use ack, revocation and focus checks passed");
    }
}
