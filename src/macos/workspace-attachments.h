// Explicit Cmd-V only. File URLs never participate in automatic clipboard sync.
#import <CommonCrypto/CommonCrypto.h>
static const NSUInteger AttachmentLimit = 32*1024*1024;
static const NSUInteger AttachmentChunk = 512*1024;

static BOOL PrivatePasteboard(NSPasteboard *board) {
    return [board.types containsObject:@"org.nspasteboard.ConcealedType"] ||
           [board.types containsObject:@"org.nspasteboard.TransientType"];
}
static BOOL HasImage(NSPasteboard *board) {
    return [board availableTypeFromArray:@[NSPasteboardTypePNG,NSPasteboardTypeTIFF,@"public.jpeg",@"org.webmproject.webp"]]!=nil;
}
static NSData *ClipboardPNG(NSPasteboard *board) {
    NSPasteboardType type=[board availableTypeFromArray:@[NSPasteboardTypePNG,NSPasteboardTypeTIFF,@"public.jpeg",@"org.webmproject.webp"]];
    NSData *raw=type?[board dataForType:type]:nil;
    if(!raw.length || raw.length>64*1024*1024)return nil;
    if([type isEqual:NSPasteboardTypePNG])
        return raw.length>=8 && !memcmp(raw.bytes,"\x89PNG\r\n\x1a\n",8)?raw:nil;
    NSBitmapImageRep *image=[[NSBitmapImageRep alloc]initWithData:raw];
    if(!image || (double)image.pixelsWide*image.pixelsHigh>32000000)return nil;
    return [image representationUsingType:NSBitmapImageFileTypePNG properties:@{}];
}
static NSData *ReadAttachment(NSURL *url, NSUInteger remaining) {
    NSString *name=url.lastPathComponent;
    if(!url.isFileURL || (url.host.length && ![url.host isEqual:@"localhost"]) ||
       !name.length || [name hasPrefix:@"."] || [name containsString:@"\\"] ||
       [name rangeOfCharacterFromSet:NSCharacterSet.controlCharacterSet].location!=NSNotFound ||
       [name lengthOfBytesUsingEncoding:NSUTF8StringEncoding]>255)return nil;
    int fd=open(url.fileSystemRepresentation,O_RDONLY|O_NOFOLLOW|O_NONBLOCK|O_CLOEXEC);
    if(fd<0)return nil;
    struct stat s;
    if(fstat(fd,&s) || !S_ISREG(s.st_mode) || s.st_size<0 || (NSUInteger)s.st_size>remaining){
        close(fd);return nil;
    }
    NSFileHandle *file=[[NSFileHandle alloc]initWithFileDescriptor:fd closeOnDealloc:YES];
    NSData *data=[file readDataUpToLength:(NSUInteger)s.st_size+1 error:NULL];
    [file closeFile];
    if(!data || data.length!=(NSUInteger)s.st_size)return nil;
    // A pasted file may be a private key even without a recognizable extension.
    NSData *marker=[@"PRIVATE KEY-----" dataUsingEncoding:NSASCIIStringEncoding];
    if([data rangeOfData:marker options:0 range:NSMakeRange(0,MIN(data.length,4096))].location!=NSNotFound)return nil;
    return data;
}

@interface WorkspacePaste : NSObject
@property(copy) NSString *identifier;
@property(copy) NSString *ticket;
@property(copy) BOOL (^current)(void);
@property(copy) void (^completion)(BOOL);
@property(strong) NSData *data;
@property(strong) NSDictionary *header;
@property NSTimeInterval deadline;
@property NSUInteger offset;
@property BOOL sent;
@end

@implementation WorkspacePaste
- (BOOL)prepareFiles:(NSArray<NSURL *>*)urls image:(NSData*)png {
    if(urls.count>200 || (!urls.count && !png.length) || png.length>AttachmentLimit)return NO;
    NSMutableData *body=[NSMutableData data];
    NSMutableArray *items=[NSMutableArray array];
    if(png){
        [body appendData:png];
        [items addObject:@{@"name":@"image.png",@"size":@(png.length)}];
    }else{
        for(NSURL *url in urls){
            @autoreleasepool {
                NSData *data=ReadAttachment(url,AttachmentLimit-body.length);
                if(!data)return NO;
                [body appendData:data];
                [items addObject:@{@"name":url.lastPathComponent,@"size":@(data.length)}];
            }
        }
    }
    unsigned char digest[CC_SHA256_DIGEST_LENGTH];
    CC_SHA256(body.bytes,(CC_LONG)body.length,digest);
    NSMutableString *hex=[NSMutableString string];
    for(int i=0;i<CC_SHA256_DIGEST_LENGTH;i++)[hex appendFormat:@"%02x",digest[i]];
    self.data=body;
    self.header=@{@"step":@"begin",@"kind":png?@"png":@"files",@"items":items,@"sha256":hex};
    return YES;
}
- (NSDictionary*)nextFrame {
    if(!self.data || self.sent)return nil;
    NSMutableDictionary *msg=[@{@"v":@2,@"id":self.ticket,@"paste":self.identifier}mutableCopy];
    if(self.header){
        [msg addEntriesFromDictionary:self.header];self.header=nil;
    }else if(self.offset<self.data.length){
        NSUInteger n=MIN(AttachmentChunk,self.data.length-self.offset);
        NSData *chunk=[self.data subdataWithRange:NSMakeRange(self.offset,n)];
        msg[@"step"]=@"chunk";msg[@"offset"]=@(self.offset);msg[@"data"]=[chunk base64EncodedStringWithOptions:0];
        self.offset+=n;
    }else{
        msg[@"step"]=@"end";self.sent=YES;self.data=nil;
    }
    return msg;
}
@end
